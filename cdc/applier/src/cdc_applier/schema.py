"""Kafka Connect (JsonConverter, schemas.enable=true) schemas -> Arrow / Delta types.

Debezium describes every column with a Connect type plus an optional semantic ``name``.
The mapping keeps the source type as closely as Delta allows (same rules as the batch
bronze spec):

=====================================================  ==========================  ======
Connect type / semantic name                           Arrow / Delta                notes
=====================================================  ==========================  ======
int8 / int16 / int32 / int64                           int8 / int16 / int32 / int64
float / double                                         float32 / float64
boolean                                                bool
string (also Json, Uuid, Enum, EnumSet, Xml, ...)      string
bytes, io.debezium.data.Bits                           binary                       base64 in JSON
org.apache.kafka.connect.data.Decimal (precise mode)   decimal128(p, s)             string if p > 38
io.debezium.data.VariableScaleDecimal                  string                       Postgres numeric, no (p,s)
io.debezium.time.Date, connect Date                    date32                       days since epoch
io.debezium.time.Timestamp / MicroTimestamp / Nano     timestamp(us, UTC)           wall clock taken as UTC
io.debezium.time.ZonedTimestamp                        timestamp(us, UTC)           ISO-8601 string
io.debezium.time.Time / MicroTime / NanoTime           string 'HH:MM:SS.ffffff'     Delta has no time type
io.debezium.time.ZonedTime, Interval                   string
io.debezium.time.Year                                  int32
io.debezium.time.MicroDuration (interval numeric)      int64                        microseconds
array<T>                                               list<T>
struct / map (e.g. geometry)                           string (JSON)
=====================================================  ==========================  ======
"""

from __future__ import annotations

import base64
import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Context, Decimal
from typing import Any

import orjson
import pyarrow as pa

TIMESTAMP = pa.timestamp("us", tz="UTC")
UNAVAILABLE = "__debezium_unavailable_value"
_UNAVAILABLE_B64 = base64.b64encode(UNAVAILABLE.encode()).decode()

_INT_TYPES = {"int8": pa.int8(), "int16": pa.int16(), "int32": pa.int32(), "int64": pa.int64()}
_PRIMITIVES = {
    **_INT_TYPES,
    "float": pa.float32(),
    "float32": pa.float32(),
    "double": pa.float64(),
    "float64": pa.float64(),
    "boolean": pa.bool_(),
    "string": pa.string(),
}
_TS_MILLIS = ("io.debezium.time.Timestamp", "org.apache.kafka.connect.data.Timestamp")
_TS_MICROS = ("io.debezium.time.MicroTimestamp",)
_TS_NANOS = ("io.debezium.time.NanoTimestamp",)
_DATES = ("io.debezium.time.Date", "org.apache.kafka.connect.data.Date")
_TIME_UNITS = {
    "io.debezium.time.Time": 1000,
    "org.apache.kafka.connect.data.Time": 1000,
    "io.debezium.time.MicroTime": 1,
    "io.debezium.time.NanoTime": 0.001,
}


class SchemaError(ValueError):
    """A message schema cannot be mapped (e.g. converter without schemas)."""


@dataclass(frozen=True)
class Column:
    """One column: its Arrow type and how to turn the JSON values into an Arrow array."""

    name: str
    arrow_type: pa.DataType
    kind: str  # identity | ts_millis | ts_micros | ts_nanos | date | py
    to_py: Callable[[Any], Any] | None = None
    binary_like: bool = False

    def build(self, values: Sequence[Any]) -> pa.Array:
        if self.kind == "identity":
            return pa.array(values, type=self.arrow_type)
        if self.kind == "date":
            return pa.array(values, type=pa.int32()).cast(pa.date32())
        if self.kind in ("ts_millis", "ts_micros", "ts_nanos"):
            unit = {"ts_millis": "ms", "ts_micros": "us", "ts_nanos": "ns"}[self.kind]
            raw = pa.array(values, type=pa.int64()).cast(pa.timestamp(unit, tz="UTC"))
            return raw.cast(TIMESTAMP, safe=False)
        convert = self.to_py
        assert convert is not None
        return pa.array([None if v is None else convert(v) for v in values], type=self.arrow_type)


@dataclass(frozen=True)
class RowSchema:
    """The columns of a table as described by one Debezium value schema."""

    columns: tuple
    # decimals with more digits than a float holds: see `events.EventParser`
    wide_decimals: tuple[str, ...] = ()

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.columns]

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)


def row_schema_from_envelope(envelope_schema: dict[str, Any]) -> RowSchema:
    """Extract the table row schema (the ``after``/``before`` struct) from an envelope schema."""
    if not isinstance(envelope_schema, dict) or envelope_schema.get("type") != "struct":
        raise SchemaError(
            "message has no Connect schema: the applier needs value.converter.schemas.enable=true"
        )
    fields = {f.get("field"): f for f in envelope_schema.get("fields", [])}
    row = fields.get("after") or fields.get("before")
    if row is None or row.get("type") != "struct":
        raise SchemaError(f"not a Debezium change event envelope (schema {envelope_schema.get('name')!r})")
    return RowSchema(tuple(column_for(f) for f in row.get("fields", [])), wide_decimals(row))


def column_for(field_schema: dict[str, Any]) -> Column:
    name = field_schema["field"]
    arrow_type, kind, to_py, binary_like = _mapping(field_schema)
    return Column(name=name, arrow_type=arrow_type, kind=kind, to_py=to_py, binary_like=binary_like)


TypeMapping = tuple[
    pa.DataType, str, Callable[[Any], Any] | None, bool
]  # arrow type, kind, to_py, binary_like
MAX_DECIMAL128_PRECISION = 38
FLOAT_DIGITS = 15  # every decimal of so many digits survives being read as a float
# Python rounds every calculation with a Decimal to the 28 digits of its default context: use this one.
EXACT = Context(prec=MAX_PREC, Emax=MAX_EMAX, Emin=MIN_EMIN)
DECIMAL = "org.apache.kafka.connect.data.Decimal"
_FIXED_LOGICAL_TYPES: dict[str, TypeMapping] = {
    **{name: (TIMESTAMP, "ts_millis", None, False) for name in _TS_MILLIS},
    **{name: (TIMESTAMP, "ts_micros", None, False) for name in _TS_MICROS},
    **{name: (TIMESTAMP, "ts_nanos", None, False) for name in _TS_NANOS},
    **{name: (pa.date32(), "date", None, False) for name in _DATES},
    "io.debezium.time.Year": (pa.int32(), "identity", None, False),
}


def _mapping(schema: dict[str, Any]) -> TypeMapping:
    logical = _logical_type_mapping(schema.get("name"), schema.get("parameters") or {})
    return logical if logical is not None else _connect_type_mapping(schema)


def _logical_type_mapping(semantic_name: str | None, params: dict[str, Any]) -> TypeMapping | None:
    if semantic_name == DECIMAL:
        return _decimal_mapping(params)
    if semantic_name == "io.debezium.data.VariableScaleDecimal":
        return pa.string(), "py", _variable_scale_decimal, False
    if semantic_name == "io.debezium.time.ZonedTimestamp":
        return TIMESTAMP, "py", parse_zoned_timestamp, False
    if semantic_name in _TIME_UNITS:
        factor = _TIME_UNITS[semantic_name]
        return pa.string(), "py", lambda v, f=factor: format_time_micros(int(v * f)), False
    return _FIXED_LOGICAL_TYPES.get(semantic_name or "")


def _precision(params: dict[str, Any]) -> int:
    return int(params.get("connect.decimal.precision", MAX_DECIMAL128_PRECISION))


def wide_decimals(struct: dict[str, Any]) -> tuple[str, ...]:
    return tuple(f["field"] for f in (struct or {}).get("fields") or [] if _is_wide_decimal(f))


def _is_wide_decimal(schema: dict[str, Any]) -> bool:
    if schema.get("type") == "array":
        return _is_wide_decimal(schema.get("items") or {})
    return schema.get("name") == DECIMAL and _precision(schema.get("parameters") or {}) > FLOAT_DIGITS


def _decimal_mapping(params: dict[str, Any]) -> TypeMapping:
    scale = int(params.get("scale", 0))
    precision = _precision(params)
    if precision <= MAX_DECIMAL128_PRECISION and scale <= precision:
        return pa.decimal128(precision, scale), "py", _decimal_converter(scale), False
    return pa.string(), "py", lambda v: str(_decode_decimal(v, scale)), False


def _connect_type_mapping(schema: dict[str, Any]) -> TypeMapping:
    connect_type = schema.get("type")
    if connect_type in _PRIMITIVES:
        return _PRIMITIVES[connect_type], "identity", None, False
    if connect_type == "bytes":
        return pa.binary(), "py", _b64decode, True
    if connect_type == "array":
        item_type, item_kind, item_py, _ = _mapping(schema.get("items") or {"type": "string"})
        item_convert = _value_converter(item_type, item_kind, item_py)
        return pa.list_(item_type), "py", lambda v: [None if i is None else item_convert(i) for i in v], False
    if connect_type in ("struct", "map"):
        return pa.string(), "py", lambda v: orjson.dumps(v, option=orjson.OPT_SORT_KEYS).decode(), False
    raise SchemaError(f"unsupported Connect type {connect_type!r} (field {schema.get('field')!r})")


def _value_converter(
    arrow_type: pa.DataType, kind: str, to_py: Callable[[Any], Any] | None
) -> Callable[[Any], Any]:
    """Per-value converter (used for array items)."""
    if kind == "identity":
        return lambda v: v
    if kind == "date":
        return lambda v: dt.date(1970, 1, 1) + dt.timedelta(days=int(v))
    if kind == "ts_millis":
        return lambda v: _EPOCH + dt.timedelta(milliseconds=int(v))
    if kind == "ts_micros":
        return lambda v: _EPOCH + dt.timedelta(microseconds=int(v))
    if kind == "ts_nanos":
        return lambda v: _EPOCH + dt.timedelta(microseconds=int(v) // 1000)
    assert to_py is not None
    return to_py


_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _b64decode(value: Any) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return base64.b64decode(value)


def _decode_decimal(value: Any, scale: int) -> Decimal:
    """Connect Decimal: base64 of the big-endian two's-complement unscaled value; a JSON
    number when the converter uses decimal.format=NUMERIC."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return Decimal(str(value)).quantize(Decimal(1).scaleb(-scale, EXACT), context=EXACT)
    unscaled = int.from_bytes(base64.b64decode(value), "big", signed=True)
    return Decimal(unscaled).scaleb(-scale, EXACT)


def _decimal_converter(scale: int) -> Callable[[Any], Decimal]:
    return lambda v: _decode_decimal(v, scale)


def _variable_scale_decimal(value: Any) -> str:
    if isinstance(value, dict):
        return str(_decode_decimal(value["value"], int(value["scale"])))
    return str(value)


def parse_zoned_timestamp(value: str) -> dt.datetime:
    """ISO-8601 with offset ('2024-01-02T03:04:05.123456Z', '+02:00') -> aware UTC datetime."""
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00") if value.endswith("Z") else value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def format_time_micros(micros: int) -> str:
    """Microseconds since midnight -> 'HH:MM:SS.ffffff' (Postgres allows 24:00:00)."""
    seconds, fraction = divmod(micros, 1_000_000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02d}:{minute:02d}:{sec:02d}.{fraction:06d}"


def is_unavailable(value: Any) -> bool:
    """Debezium's placeholder for unchanged TOASTed values (Postgres REPLICA IDENTITY DEFAULT)."""
    if isinstance(value, str):
        return value in (UNAVAILABLE, _UNAVAILABLE_B64)
    if isinstance(value, list) and len(value) == 1:
        return is_unavailable(value[0])
    return False
