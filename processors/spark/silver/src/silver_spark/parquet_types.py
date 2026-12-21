"""Parquet types Spark does not map one-to-one: nanosecond timestamps and unsigned integers.

SILVER_JOB_SPEC.md (Source, Types and casts) reads timestamps of any unit as
``timestamp(us, UTC)`` and keeps the bronze type of columns that are not cast. Spark 4
refuses ``INT64 TIMESTAMP(NANOS)`` (``PARQUET_TYPE_ILLEGAL``) and reads ``UINT_8/16/32/64``
as ``int16/int32/int64/decimal(20,0)``, which it then writes.

* The bronze footers are read through parquet-hadoop (py4j, same Hadoop configuration and
  credentials as Spark) to find these columns; Spark's own schema cannot tell an uint8
  from an int16.
* Nanosecond columns are read with ``spark.sql.legacy.parquet.nanosAsLong`` (INT64 nanos
  since the epoch, zoned or not) and converted in SQL with integer arithmetic, rounding to
  the nearest microsecond, halves away from zero, like DuckDB. This keeps the exact value (no double
  round trip) and needs no extra read; a pyarrow pre-pass would copy the whole dataset.
* Unsigned columns that reach the output with their bronze type are restored after Spark
  wrote the staged files: each such file is copied to local disk by Hadoop, rewritten with
  pyarrow (one row group at a time, safe cast, same codec, values unchanged) and copied
  back. Only jobs whose output carries unsigned columns pay for it.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq

from .errors import JobRuntimeError

if TYPE_CHECKING:
    from pyspark.sql import SparkSession

    from .storage import Storage

log = logging.getLogger(__name__)

NANOS_CONF = "spark.sql.legacy.parquet.nanosAsLong"
_INT = re.compile(r"^INTEGER\((8|16|32|64),false\)$")
_NANOS = re.compile(r"^TIMESTAMP\(NANOS,(true|false)\)$")


@dataclass
class FooterTypes:
    """Top-level columns of a dataset whose Parquet types Spark changes."""

    nanos: set[str] = field(default_factory=set)
    unsigned: dict[str, str] = field(default_factory=dict)  # column -> uint8 / uint16 / uint32 / uint64


def classify(name: str, annotation: str | None, types: FooterTypes) -> None:
    """Record one column from the ``toString`` of its ``LogicalTypeAnnotation``."""
    if not annotation:
        return
    if _NANOS.match(annotation):
        types.nanos.add(name)
    elif m := _INT.match(annotation):
        types.unsigned.setdefault(name, f"uint{m.group(1)}")


def _read_footer_schema(jvm: Any, conf: Any, path: str) -> Any:
    parquet_hadoop = jvm.org.apache.parquet.hadoop
    try:
        source = parquet_hadoop.util.HadoopInputFile.fromPath(jvm.org.apache.hadoop.fs.Path(path), conf)
        reader = parquet_hadoop.ParquetFileReader.open(source)
        try:
            return reader.getFooter().getFileMetaData().getSchema()
        finally:
            reader.close()
    except Exception as exc:
        first_line = str(exc).splitlines()[0]
        raise JobRuntimeError(f"cannot read the Parquet footer of {path}: {first_line}") from exc


def _annotation_text(column: Any) -> str | None:
    annotation = column.getLogicalTypeAnnotation()
    return None if annotation is None else str(annotation.toString())


def scan_footers(spark: SparkSession, paths: list[str]) -> FooterTypes:
    jvm: Any = spark._jvm
    conf = spark._jsc.hadoopConfiguration()
    types = FooterTypes()
    for path in paths:
        primitives = [f for f in _read_footer_schema(jvm, conf, path).getFields() if f.isPrimitive()]
        for column in primitives:
            classify(column.getName(), _annotation_text(column), types)
    return types


def nanos_to_timestamp(expr: str) -> str:
    """INT64 nanoseconds since the epoch (``nanosAsLong``) -> TIMESTAMP,
    nearest microsecond, halves away from 0."""
    micros = f"CASE WHEN {expr} >= 0 THEN ({expr} + 500) DIV 1000 ELSE -((500 - {expr}) DIV 1000) END"
    return f"timestamp_micros(CAST({micros} AS BIGINT))"


class UnsignedRestorer:
    """Rewrites staged Parquet files with pyarrow so the given columns get their unsigned type back."""

    def __init__(self, storage: Storage, columns: dict[str, str], codec: str):
        self.storage = storage
        self.columns = columns
        self.codec = codec

    def restore(self, relatives: list[str]) -> None:
        with tempfile.TemporaryDirectory(prefix="spark-silver-uint-") as workdir:
            for index, relative in enumerate(relatives):
                self._restore_file(relative, workdir, index)
        log.info(
            "restored unsigned type(s) of %s in %d file(s)", ", ".join(sorted(self.columns)), len(relatives)
        )

    def _restore_file(self, relative: str, workdir: str, index: int) -> None:
        local_in = os.path.join(workdir, f"{index}.in.parquet")
        local_out = os.path.join(workdir, f"{index}.out.parquet")
        self.storage.copy_to_local(relative, local_in)
        source = pq.ParquetFile(local_in)
        target = self._target_schema(source.schema_arrow)
        row_groups = source.metadata.num_row_groups
        with pq.ParquetWriter(local_out, target, compression=self.codec) as writer:
            if row_groups == 0:
                writer.write_table(target.empty_table())
            for row_group in range(row_groups):
                writer.write_table(source.read_row_group(row_group).cast(target, safe=True))
        self.storage.copy_from_local(local_out, relative)

    def _target_schema(self, schema: pa.Schema) -> pa.Schema:
        fields = [self._target_field(f) for f in schema]
        metadata = {k: v for k, v in (schema.metadata or {}).items() if not k.startswith(b"org.apache.spark")}
        return pa.schema(fields, metadata=metadata or None)

    def _target_field(self, field: pa.Field) -> pa.Field:
        if field.name not in self.columns:
            return field
        return pa.field(field.name, getattr(pa, self.columns[field.name])(), nullable=True)


def restore_unsigned(storage: Storage, relatives: list[str], columns: dict[str, str], codec: str) -> None:
    """Rewrite staged Parquet files so ``columns`` get their unsigned type back."""
    if not columns or not relatives:
        return
    UnsignedRestorer(storage, columns, codec).restore(relatives)
