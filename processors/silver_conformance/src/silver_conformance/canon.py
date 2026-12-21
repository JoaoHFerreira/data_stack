"""Engine-neutral view of a silver output: canonical text of values, `_record_hash`, and the
normalised form of a dataset directory and of a result line.

Everything here is pure Python + pyarrow (no engine) so that the comparator itself is unit-tested.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import os
import urllib.parse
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
    text = next(t for p in (15, 16, 17) if float(t := f"{abs(v):.{p - 1}e}") == abs(v))
    _sign, digits, exp = Decimal(text).as_tuple()
    ds = list(digits)
    while len(ds) > 1 and ds[-1] == 0:
        ds.pop()
        assert isinstance(exp, int)
        exp += 1
    assert isinstance(exp, int)
    e = exp + len(ds) - 1
    mant = str(ds[0]) + ("." + "".join(map(str, ds[1:])) if len(ds) > 1 else "")
    return ("-" if v < 0 else "") + f"{mant}e{e}"


def canonical(v: Any, typ: pa.DataType) -> str | None:
    """Canonical text of one value of an Arrow type, as in the spec's `_record_hash` table."""
    if v is None:
        return None
    if pa.types.is_floating(typ):
        return double_text(float(v))
    if pa.types.is_boolean(typ):
        return "true" if v else "false"
    if pa.types.is_integer(typ):
        return str(int(v))
    if pa.types.is_decimal(typ):
        assert isinstance(v, Decimal)
        return f"{v.quantize(Decimal(1).scaleb(-typ.scale), context=_DEC_CTX):f}"
    if pa.types.is_timestamp(typ):
        assert isinstance(v, dt.datetime)
        if v.tzinfo is not None:
            v = v.astimezone(dt.UTC).replace(tzinfo=None)
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d}T{v.hour:02d}:{v.minute:02d}:{v.second:02d}.{v.microsecond:06d}Z"
    if pa.types.is_date(typ):
        assert isinstance(v, dt.date)
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d}"
    if pa.types.is_binary(typ) or pa.types.is_large_binary(typ) or pa.types.is_fixed_size_binary(typ):
        return bytes(v).hex()
    if pa.types.is_string(typ) or pa.types.is_large_string(typ) or pa.types.is_string_view(typ):
        return str(v)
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


def data_files(path: str) -> list[str]:
    """Parquet files of a dataset, relative to `path`, skipping `_*` / `.*` (spec: Source)."""
    out: list[str] = []
    if not os.path.isdir(path):
        return out
    for root, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("_", ".")))
        for n in names:
            if n.endswith(".parquet") and not n.startswith(("_", ".")):
                out.append(os.path.relpath(os.path.join(root, n), path))
    return sorted(out)


def read_dataset(path: str) -> dict[str, Any] | None:
    """Normalised dataset: file schema (name, type, nullable), partition columns, rows (canonical
    text, partition values as read back), sorted. `None` when the directory has no data file.

    `_silver_processed_at` is replaced by a run marker (`p0`, `p1`, ... in order of first
    appearance after sorting by value) because its value is the wall clock.
    """
    files = data_files(path)
    if not files:
        return None
    schema: list[list[Any]] | None = None
    schemas_differ: list[str] = []
    part_cols: list[str] = []
    rows: list[Row] = []
    for rel in files:
        t = pq.read_table(os.path.join(path, rel))
        s = [[f.name, type_name(f.type), f.nullable] for f in t.schema]
        if schema is None:
            schema = s
        elif s != schema:
            schemas_differ.append(rel)
        parts = [seg.split("=", 1) for seg in rel.split("/")[:-1]]
        for k, _ in parts:
            if k not in part_cols:
                part_cols.append(k)
        types = {f.name: f.type for f in t.schema}
        for r in t.to_pylist():
            row: Row = {k: canonical(v, types[k]) for k, v in r.items()}
            for k, v in parts:
                row[k] = None if v == HIVE_NULL else urllib.parse.unquote(v)
            rows.append(row)
    stamps = sorted({p for r in rows if (p := r.get("_silver_processed_at")) is not None})
    for r in rows:
        p = r.get("_silver_processed_at")
        if p is not None:
            r["_silver_processed_at"] = f"p{stamps.index(p)}"
    rows.sort(key=row_key)
    out: dict[str, Any] = {"schema": schema, "partition_by": part_cols, "rows": rows}
    if schemas_differ:
        out["schema_mismatch_files"] = len(schemas_differ)
    return out


def row_key(r: Row) -> list[tuple[str, int, str]]:
    return [(k, 0 if v is None else 1, v or "") for k, v in sorted(r.items())]


def normalise_result(res: dict[str, Any], paths: dict[str, str]) -> dict[str, Any]:
    """Result line without what legitimately differs between engines and runs: timestamps,
    engine name, file names (count per engine differs, spec: Engine differences), local paths,
    and the wording of error messages (only the status and, for gates, the rule names remain)."""
    r = dict(res)
    for k in ("started_at", "finished_at", "engine", "files", "source", "target"):
        r.pop(k, None)
    q = r.get("quarantine")
    if isinstance(q, dict):
        p = q.get("path", "")
        for name, real in paths.items():
            if p.rstrip("/") == real.rstrip("/"):
                p = f"@{name}"
        r["quarantine"] = {"path": p, "has_files": bool(q.get("files"))}
    if "error" in r:
        err = str(r.pop("error"))
        if r.get("status") == "failed":
            r["error_prefix"] = err.split(":", 1)[0]
    return r
