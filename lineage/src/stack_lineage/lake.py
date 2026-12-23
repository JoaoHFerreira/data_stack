"""Reads bronze, silver and quarantine datasets by the rules both job specs share."""

from __future__ import annotations

import datetime as dt
import os
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq
from pyarrow import fs

from stack_lineage.delta import DeltaLog
from stack_lineage.errors import LineageError
from stack_lineage.model import Column, Dataset
from stack_lineage.specs import INGESTED_AT

_FILE_NAME = "__filename"  # a column that pyarrow adds
_NULL_PARTITION = "__HIVE_DEFAULT_PARTITION__"
_FILE_RUN = re.compile(r"-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.parquet$")

_TypeTest = Callable[[pa.DataType], bool]
# First match wins. Names are those of the silver spec, then the ones that only bronze can have.
_TYPE_NAMES: tuple[tuple[_TypeTest, str], ...] = (
    (pa.types.is_string, "string"),
    (pa.types.is_large_string, "string"),
    (pa.types.is_string_view, "string"),
    (pa.types.is_int32, "int"),
    (pa.types.is_int64, "bigint"),
    (pa.types.is_float64, "double"),
    (pa.types.is_boolean, "boolean"),
    (pa.types.is_date, "date"),
    (pa.types.is_timestamp, "timestamp"),
    (pa.types.is_int8, "tinyint"),
    (pa.types.is_int16, "smallint"),
    (pa.types.is_uint8, "utinyint"),
    (pa.types.is_uint16, "usmallint"),
    (pa.types.is_uint32, "uint"),
    (pa.types.is_uint64, "ubigint"),
    (pa.types.is_floating, "float"),
    (pa.types.is_binary, "binary"),
    (pa.types.is_large_binary, "binary"),
    (pa.types.is_fixed_size_binary, "binary"),
)


def type_name(arrow_type: pa.DataType) -> str:
    if pa.types.is_decimal(arrow_type):
        return f"decimal({arrow_type.precision},{arrow_type.scale})"
    return next((name for test, name in _TYPE_NAMES if test(arrow_type)), "other")


def utc_text(moment: dt.datetime) -> str:
    """As in the result lines; without a time zone it is UTC, as in both specs."""
    in_utc = moment.astimezone(dt.UTC) if moment.tzinfo else moment.replace(tzinfo=dt.UTC)
    return in_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def loaded_at(footers: Iterable[pq.FileMetaData]) -> dt.datetime | None:
    """The one `_ingested_at` of all rows, from the statistics in the footers; None when they do not prove it.

    A bronze run gives all its rows the same time, and silver copies it. So a silver and a bronze table with
    the same answer hold the rows of the same bronze run, whatever the clocks and the run records say.
    """
    found: set[dt.datetime | None] = set()
    for footer in footers:
        for index in range(footer.num_row_groups):
            group = footer.row_group(index)
            found |= _extremes(group) if group.num_rows else set()
    return found.pop() if len(found) == 1 else None


def _extremes(group: pq.RowGroupMetaData) -> set[dt.datetime | None]:
    chunks = (group.column(index) for index in range(group.num_columns))
    statistics = next((c.statistics for c in chunks if c.path_in_schema == INGESTED_AT), None)
    if statistics is None or not statistics.has_min_max or statistics.null_count != 0:
        return {None}
    try:
        values = (statistics.min, statistics.max)
    except ValueError:  # nanoseconds: no engine of this repository writes them
        return {None}
    if not all(isinstance(value, dt.datetime) for value in values):
        return {None}
    return {value if value.tzinfo else value.replace(tzinfo=dt.UTC) for value in values}


@dataclass(frozen=True)
class LakeFile:
    path: str  # relative to the dataset

    @property
    def run_id(self) -> str | None:
        """The run that wrote the file, from its name (both specs, "File names")."""
        match = _FILE_RUN.search(self.path)
        return match.group(1) if match else None

    @property
    def partitions(self) -> dict[str, str | None]:
        """The ``col=value`` folders, as strings, NULL for the default partition."""
        pairs = (part.split("=", 1) for part in self.path.split("/")[:-1] if "=" in part)
        return {unquote(k): None if v == _NULL_PARTITION else unquote(v) for k, v in pairs}


class LakeDataset:
    """The Parquet files below one folder of a disk or a bucket."""

    def __init__(self, dataset: Dataset, s3: Mapping[str, Any] | None = None):
        self.dataset = dataset
        self._root = dataset.name
        self._filesystem: fs.FileSystem = fs.LocalFileSystem()
        if dataset.namespace.startswith("s3://"):
            self._root = f"{dataset.namespace.removeprefix('s3://')}/{dataset.name}"
            self._filesystem = _s3_filesystem(s3 or {})

    def files(self) -> list[LakeFile]:
        """Every data file, sorted by path; names that start with ``_`` or ``.`` are not data."""
        return [file for file in self.all_files() if not _is_hidden(file.path)]

    def all_files(self) -> list[LakeFile]:
        """Also below folders such as ``_ingest_date=...``, which the specs' readers leave out."""
        selector = fs.FileSelector(self._root, recursive=True, allow_not_found=True)
        try:
            found = self._filesystem.get_file_info(selector)
        except OSError as exc:
            raise LineageError(f"cannot list {self.dataset}: {exc}") from None
        relative = [posixpath.relpath(info.path, self._root) for info in found if info.is_file]
        return [LakeFile(path) for path in sorted(relative) if path.endswith(".parquet")]

    def columns(self) -> tuple[Column, ...] | None:
        """The union of the files' columns in the order of the silver spec, None without files.

        A Delta table says itself which columns it has: some of its files are of older versions.
        """
        log = DeltaLog(self._filesystem, self._root)
        if log.exists:
            return log.columns()
        files = self.files()
        if not files:
            return None
        found: dict[str, str] = {}
        partitions: dict[str, str] = {}
        for index, file in enumerate(files):
            types = {field.name: type_name(field.type) for field in self.schema(file)}
            later = sorted(types) if index else list(types)
            found |= {name: types[name] for name in later if name not in found}
            partitions |= dict.fromkeys(file.partitions, "string")
        return tuple(Column(name, kind) for name, kind in {**found, **partitions}.items())

    def loaded_at(self) -> dt.datetime | None:
        return loaded_at(self._footer(file) for file in self.files())

    @property
    def delta_log(self) -> DeltaLog:
        return DeltaLog(self._filesystem, self._root)

    def are_there(self, files: Sequence[LakeFile]) -> bool:
        found = self._filesystem.get_file_info([posixpath.join(self._root, file.path) for file in files])
        return all(info.is_file for info in found)

    def rows(
        self, files: Sequence[LakeFile], schema: pa.Schema, condition: pc.Expression
    ) -> Iterator[tuple[LakeFile, dict[str, Any]]]:
        """The rows of ``files`` that meet the condition, with the columns of ``schema`` only.

        A column that a file does not have is NULL.
        """
        if not files:
            return
        paths = {posixpath.join(self._root, file.path): file for file in files}
        try:
            found = ds.dataset(list(paths), schema=schema, format="parquet", filesystem=self._filesystem)
            table = found.to_table(columns=[*schema.names, _FILE_NAME], filter=condition)
        except (OSError, pa.ArrowException) as exc:
            raise LineageError(f"cannot read {self.dataset}: {exc}") from None
        for row in table.to_pylist():
            yield paths[row.pop(_FILE_NAME)], row

    def schema(self, file: LakeFile) -> pa.Schema:
        with self._open(file) as handle:
            return pq.read_schema(handle)

    def _footer(self, file: LakeFile) -> pq.FileMetaData:
        with self._open(file) as handle:
            return pq.read_metadata(handle)

    def tables(self) -> Iterator[tuple[LakeFile, pa.Table]]:
        for file in self.files():
            yield file, self.table(file)

    def table(self, file: LakeFile) -> pa.Table:
        """One file, with its partition columns as strings."""
        with self._open(file) as handle:
            table = pq.ParquetFile(handle).read()
        for name, value in file.partitions.items():
            if name not in table.column_names:
                table = table.append_column(name, pa.array([value] * table.num_rows, pa.string()))
        return table

    def _open(self, file: LakeFile) -> pa.NativeFile:
        try:
            return self._filesystem.open_input_file(posixpath.join(self._root, file.path))
        except OSError as exc:
            raise LineageError(f"cannot read {self.dataset}/{file.path}: {exc}") from None


def _is_hidden(relative_path: str) -> bool:
    return any(part.startswith(("_", ".")) for part in relative_path.split("/"))


def _s3_filesystem(options: Mapping[str, Any]) -> fs.S3FileSystem:
    """The job's ``s3`` block first, then the AWS variables, as in both specs."""
    environment = {name: value.strip() for name, value in os.environ.items() if value.strip()}
    endpoint = (
        options.get("endpoint_url")
        or environment.get("AWS_ENDPOINT_URL_S3")
        or environment.get("AWS_ENDPOINT_URL")
    )
    region = (
        options.get("region")
        or environment.get("AWS_REGION")
        or environment.get("AWS_DEFAULT_REGION")
        or "us-east-1"
    )
    if endpoint is None:
        return fs.S3FileSystem(region=region)
    scheme, _, host = endpoint.partition("://")
    return fs.S3FileSystem(region=region, endpoint_override=host, scheme=scheme)
