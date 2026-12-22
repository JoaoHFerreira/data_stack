"""Engine-neutral view of a silver output: canonical text of values, `_record_hash`, and the
normalised form of a dataset directory and of a result line.

Everything here is pure Python + pyarrow (no engine) so that the comparator itself is unit-tested.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import os
import re
import urllib.parse
from collections.abc import Callable
from decimal import Context, Decimal
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

AUDIT_COLUMNS = ("_ingested_at", "_source", "_silver_processed_at", "_record_hash")
REJECTION = "_rejection_reason"
HIVE_NULL = "__HIVE_DEFAULT_PARTITION__"
UNIT_SEP = "\x1f"
NULL_MARK = "\x1e"

_DEC_CTX = Context(prec=100)
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")

Row = dict[str, str | None]


def double_text(v: float) -> str:
    """First of 15/16/17 significant digits that round-trips, normalised (spec: `_record_hash`).

    Correctly rounded like C `%.<p-1>e`; for normal doubles this is the shortest round-trip text,
    for subnormals it can be longer (`5e-324` -> `4.94065645841247e-324`)."""
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "Infinity" if v > 0 else "-Infinity"
    if v == 0:
        return "0e0"
    sign = "-" if v < 0 else ""
    return sign + _normalised_scientific(_round_trip_text(abs(v)))


def _round_trip_text(magnitude: float) -> str:
    for precision in (15, 16):
        text = f"{magnitude:.{precision - 1}e}"
        if float(text) == magnitude:
            return text
    return f"{magnitude:.16e}"


def _normalised_scientific(text: str) -> str:
    """`1.2300e5` -> `1.23e5`: no trailing zero digits, no `+`, no exponent padding."""
    _sign, digit_tuple, exponent = Decimal(text).as_tuple()
    assert isinstance(exponent, int)
    digits = list(digit_tuple)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exponent += 1
    leading_exponent = exponent + len(digits) - 1
    fraction = "".join(map(str, digits[1:]))
    mantissa = f"{digits[0]}.{fraction}" if fraction else str(digits[0])
    return f"{mantissa}e{leading_exponent}"


def _decimal_text(v: Any, typ: pa.DataType) -> str:
    assert isinstance(v, Decimal)
    return f"{v.quantize(Decimal(1).scaleb(-typ.scale), context=_DEC_CTX):f}"


def _timestamp_text(v: Any, _typ: pa.DataType) -> str:
    assert isinstance(v, dt.datetime)
    utc = v.astimezone(dt.UTC).replace(tzinfo=None) if v.tzinfo is not None else v
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}.{utc.microsecond:06d}Z"
    )


def _date_text(v: Any, _typ: pa.DataType) -> str:
    assert isinstance(v, dt.date)
    return f"{v.year:04d}-{v.month:02d}-{v.day:02d}"


def _is_binary(typ: pa.DataType) -> bool:
    return pa.types.is_binary(typ) or pa.types.is_large_binary(typ) or pa.types.is_fixed_size_binary(typ)


def _is_string(typ: pa.DataType) -> bool:
    return pa.types.is_string(typ) or pa.types.is_large_string(typ) or pa.types.is_string_view(typ)


# Checked in order, first match wins (the order of the spec's `_record_hash` table).
_CANONICAL_TEXT: tuple[tuple[Callable[[pa.DataType], bool], Callable[[Any, pa.DataType], str]], ...] = (
    (pa.types.is_floating, lambda v, _t: double_text(float(v))),
    (pa.types.is_boolean, lambda v, _t: "true" if v else "false"),
    (pa.types.is_integer, lambda v, _t: str(int(v))),
    (pa.types.is_decimal, _decimal_text),
    (pa.types.is_timestamp, _timestamp_text),
    (pa.types.is_date, _date_text),
    (_is_binary, lambda v, _t: bytes(v).hex()),
    (_is_string, lambda v, _t: str(v)),
)


def canonical(v: Any, typ: pa.DataType) -> str | None:
    """Canonical text of one value of an Arrow type, as in the spec's `_record_hash` table."""
    if v is None:
        return None
    for matches, to_text in _CANONICAL_TEXT:
        if matches(typ):
            return to_text(v, typ)
    raise TypeError(f"no canonical text for {typ}")


def record_hash(values: list[str | None]) -> str:
    """`_record_hash` of canonical texts in hashed-column order."""
    text = UNIT_SEP.join(NULL_MARK if t is None else t for t in values)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def type_name(typ: pa.DataType) -> str:
    """Stable spelling of an Arrow type (time-zone spellings of UTC are unified)."""
    if pa.types.is_timestamp(typ):
        tz = typ.tz
        if tz in ("UTC", "+00:00", "Etc/UTC", "Z"):
            tz = "UTC"
        return f"timestamp[{typ.unit}, tz={tz}]" if tz else f"timestamp[{typ.unit}]"
    return str(typ)


def _is_data_name(name: str) -> bool:
    return not name.startswith(("_", "."))


def data_files(path: str) -> list[str]:
    """Parquet files of a dataset, relative to `path`, skipping `_*` / `.*` (spec: Source)."""
    if not os.path.isdir(path):
        return []
    found: list[str] = []
    for root, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if _is_data_name(d))
        found += [
            os.path.relpath(os.path.join(root, n), path)
            for n in names
            if n.endswith(".parquet") and _is_data_name(n)
        ]
    return sorted(found)


class DatasetReader:
    """Accumulates the files of one dataset directory into its normalised document."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.schema: list[list[Any]] | None = None
        self.mismatched_files = 0
        self.partition_columns: list[str] = []
        self.rows: list[Row] = []

    def read_file(self, relative: str) -> None:
        table = pq.read_table(os.path.join(self.path, relative))
        self._record_schema([[f.name, type_name(f.type), f.nullable] for f in table.schema])
        partitions = [segment.split("=", 1) for segment in relative.split("/")[:-1]]
        for column, _ in partitions:
            if column not in self.partition_columns:
                self.partition_columns.append(column)
        types = {f.name: f.type for f in table.schema}
        for record in table.to_pylist():
            row: Row = {k: canonical(v, types[k]) for k, v in record.items()}
            row.update({k: None if v == HIVE_NULL else urllib.parse.unquote(v) for k, v in partitions})
            self.rows.append(row)

    def _record_schema(self, schema: list[list[Any]]) -> None:
        if self.schema is None:
            self.schema = schema
        elif schema != self.schema:
            self.mismatched_files += 1

    def _mark_processed_runs(self) -> None:
        stamps = sorted({p for r in self.rows if (p := r.get("_silver_processed_at")) is not None})
        for row in self.rows:
            stamp = row.get("_silver_processed_at")
            if stamp is not None:
                row["_silver_processed_at"] = f"p{stamps.index(stamp)}"

    def document(self) -> dict[str, Any]:
        self._mark_processed_runs()
        self.rows.sort(key=row_key)
        out: dict[str, Any] = {
            "schema": self.schema,
            "partition_by": self.partition_columns,
            "rows": self.rows,
        }
        if self.mismatched_files:
            out["schema_mismatch_files"] = self.mismatched_files
        return out


def read_dataset(path: str) -> dict[str, Any] | None:
    """Normalised dataset: file schema (name, type, nullable), partition columns, rows (canonical
    text, partition values as read back), sorted. `None` when the directory has no data file.

    `_silver_processed_at` is replaced by a run marker (`p0`, `p1`, ... in order of first
    appearance after sorting by value) because its value is the wall clock.
    """
    files = data_files(path)
    if not files:
        return None
    reader = DatasetReader(path)
    for relative in files:
        reader.read_file(relative)
    return reader.document()


def _placeholder(path: str, paths: dict[str, str]) -> str:
    """`@<name>` for one of the case's temporary paths, else the path itself."""
    return next((f"@{name}" for name, real in paths.items() if path.rstrip("/") == real.rstrip("/")), path)


def result_file_name(target: str, run_id: str) -> str:
    """The file name of the spec ("Stored results")."""
    digest = hashlib.sha256(f"{target}{UNIT_SEP}{run_id}".encode()).hexdigest()
    return f"result-{digest[:32]}.parquet"


def _normalise_stored_row(row: Row, stamps: list[str], engine: str, paths: dict[str, str]) -> None:
    started_at, run_id, error = row["started_at"] or "", row["run_id"] or "", row["error"]
    row["started_at"] = f"p{stamps.index(started_at)}"
    row["target"] = _placeholder(row["target"] or "", paths)
    if row["engine"] == engine:
        row["engine"] = "@engine"
    if _UUID.fullmatch(run_id):
        row["run_id"] = "@uuid"
    if error is not None:
        row["error"] = error.split(":", 1)[0]


def read_results(name: str, engine: str, paths: dict[str, str]) -> dict[str, Any] | None:
    """The stored results (spec: Stored results) as a dataset, without what legitimately differs between
    engines and runs. The files must have the names the spec gives them: the name is what makes a
    retry replace the result of the first attempt."""
    path = paths[name]
    doc = read_dataset(path)
    if doc is None:
        return None
    rows: list[Row] = doc["rows"]
    names = {result_file_name(r["target"] or "", r["run_id"] or "") for r in rows}
    if names != set(data_files(path)):
        doc["wrong_file_names"] = data_files(path)
    stamps = sorted({r["started_at"] or "" for r in rows})
    for row in rows:
        _normalise_stored_row(row, stamps, engine, paths)
    rows.sort(key=row_key)
    return doc


def row_key(r: Row) -> list[tuple[str, int, str]]:
    return [(k, 0 if v is None else 1, v or "") for k, v in sorted(r.items())]


def _column_text(column: dict[str, Any]) -> Any:
    """One line of a golden file for one output column; anything unexpected stays as it is."""
    if set(column) != {"name", "type", "source"}:
        return column
    source = "added by the job" if column["source"] is None else f"from {column['source']}"
    return f"{column['name']}: {column['type']}, {source}"


def normalise_result(res: dict[str, Any], paths: dict[str, str]) -> dict[str, Any]:
    """Result line without what legitimately differs between engines and runs: timestamps, the run
    (``identity.py`` checks it), engine name, file names (count per engine differs, spec: Engine
    differences), local paths, and the wording of error messages (only the status and, for gates, the
    rule names remain)."""
    r = dict(res)
    for k in ("started_at", "finished_at", "run_id", "processed_at", "engine", "files", "source", "target"):
        r.pop(k, None)
    q = r.get("quarantine")
    if isinstance(q, dict):
        r["quarantine"] = {"path": _placeholder(q.get("path", ""), paths), "has_files": bool(q.get("files"))}
    if isinstance(r.get("columns"), list):
        r["columns"] = [_column_text(column) for column in r["columns"]]
    if "error" in r:
        err = str(r.pop("error"))
        if r.get("status") == "failed":
            r["error_prefix"] = err.split(":", 1)[0]
    return r
