"""Parse Debezium change events (JsonConverter with schemas) into :class:`ChangeEvent`.

Ordering
--------
Every event gets a **position**: a fixed-width string whose lexicographic order is the
order of the change in the source database, so that it can be compared inside a Delta
MERGE predicate (``s._cdc_position > t._cdc_position``) and stored in the table.

* PostgreSQL: ``<lsn:020d>.<ts_ms:015d>``. ``source.lsn`` is the WAL position of the
  change itself; it grows with every change, also inside a transaction, and two
  transactions cannot change the same row concurrently (row locks), so per key it is the
  commit order. ``source.sequence[0]`` (last commit LSN) is not used: it is null for the
  first transaction after a connector restart.
* MySQL: ``<binlog file number:010d>.<pos:020d>.<row:010d>.<ts_ms:015d>``. ``pos`` is the
  position of the row event in the binlog and ``row`` the row inside a multi-row event.
  GTIDs are kept in the change log but not used for ordering: they are only comparable
  for the same server UUID.

``ts_ms`` (the source commit time) breaks ties; within a batch the Kafka offset breaks the
remaining ones (same key -> same partition -> offset order is emission order).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import orjson

from cdc_applier.schema import RowSchema, SchemaError, row_schema_from_envelope, wide_decimals

OPS_WITH_AFTER = ("c", "u", "r")
# An incremental snapshot row is correct as of its place in the topic (Debezium's DBLog
# watermarks drop rows changed inside the snapshot window), so its position is the last
# real position seen in its partition plus this suffix: it sorts after that position and
# before any later one (positions are fixed width).
DERIVED_SUFFIX = "~"
OP_DELETE = "d"
OP_TOMBSTONE = "tombstone"
_SCHEMA_PREFIX = b'{"schema":'
_PAYLOAD_MARK = b',"payload":'
_SCHEMA_CACHE_LIMIT = 256


@dataclass(frozen=True)
class KafkaRecord:
    topic: str
    partition: int
    offset: int
    kafka_ts_ms: int | None
    key: bytes | None
    value: bytes | None


class EventError(ValueError):
    """A message is not a Debezium change event the applier can apply."""


@dataclass
class ChangeEvent:
    topic: str
    partition: int
    offset: int
    kafka_ts_ms: int | None
    key: tuple[Any, ...]  # hashable primary key values (dedup key)
    key_values: dict[str, Any]  # primary key column -> raw JSON value
    op: str  # c | u | d | r | t | m | tombstone
    row: dict[str, Any] | None  # raw JSON row: "after" (c/u/r) or "before" (d)
    schema: RowSchema | None  # schema of `row`
    position: str  # sortable source position ("" for tombstones / not yet derived)
    source_ts_ms: int | None
    ts_ms: int | None  # when Debezium processed the change
    source: dict[str, Any]
    raw_key: bytes | None
    raw_value: bytes | None

    @property
    def is_tombstone(self) -> bool:
        return self.op == OP_TOMBSTONE

    @property
    def is_delete(self) -> bool:
        return self.op == OP_DELETE

    def sort_key(self) -> tuple[str, int]:
        return (self.position, self.offset)


def postgres_position(source: dict[str, Any]) -> str:
    lsn = source.get("lsn")
    if lsn is None:
        raise EventError("postgres event without source.lsn")
    return f"{int(lsn):020d}.{int(source.get('ts_ms') or 0):015d}"


def mysql_position(source: dict[str, Any]) -> str:
    file = source.get("file") or ""
    suffix = file.rsplit(".", 1)[-1]
    if not suffix.isdigit():
        raise EventError(f"mysql event with an unexpected binlog file name {file!r}")
    return (
        f"{int(suffix):010d}.{int(source.get('pos') or 0):020d}."
        f"{int(source.get('row') or 0):010d}.{int(source.get('ts_ms') or 0):015d}"
    )


POSITIONS: dict[str, Callable[[dict[str, Any]], str]] = {
    "postgres": postgres_position,
    "mysql": mysql_position,
}


def _hashable(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return orjson.dumps(value, option=orjson.OPT_SORT_KEYS)
    return value


def _has_float(value: Any) -> bool:
    return any(map(_has_float, value)) if isinstance(value, list) else isinstance(value, float)


def _with_all_digits(values: Any, decimals: tuple[str, ...], message: bytes, image: str | None = None) -> Any:
    """``values`` with every digit of its ``decimals`` when they came as JSON numbers
    (decimal.format=NUMERIC): orjson reads those as floats. Slow, so only then."""
    if not values or not decimals or not _has_float([values.get(name) for name in decimals]):
        return values
    exact = json.loads(message, parse_float=Decimal)["payload"]
    exact = exact if image is None else exact[image]
    return {**values, **{name: exact[name] for name in decimals if name in values}}


class EventParser:
    """Turns raw Kafka records of one table topic into :class:`ChangeEvent` objects.

    Value schemas are cached by their raw bytes, so the (large, repeated) schema JSON of
    each message is parsed once per schema version.
    """

    def __init__(self, connector: str, primary_key: tuple[str, ...] = ()):
        if connector not in POSITIONS:
            raise ValueError(f"unknown connector {connector!r}")
        self.connector = connector
        self._position = POSITIONS[connector]
        self.primary_key = tuple(primary_key)
        self._schemas: dict[bytes, RowSchema] = {}

    def parse(self, record: KafkaRecord) -> ChangeEvent:
        key_values = self._key_values(record.key, record.topic, record.offset)
        if record.value is None:
            return self._tombstone(record, key_values)
        schema_bytes, payload = self._split(record.value, record.topic, record.offset)
        if not isinstance(payload, dict) or "op" not in payload:
            raise EventError(
                f"{record.topic}@{record.partition}:{record.offset}: not a Debezium change event (no 'op')"
            )
        op = payload["op"]
        source = payload.get("source") or {}
        row: dict[str, Any] | None = None
        schema: RowSchema | None = None
        if op in OPS_WITH_AFTER or op == OP_DELETE:
            image = "before" if op == OP_DELETE else "after"
            schema = self._schema(schema_bytes, record.topic, record.offset)
            row = _with_all_digits(payload.get(image), schema.wide_decimals, record.value, image)
        return ChangeEvent(
            topic=record.topic,
            partition=record.partition,
            offset=record.offset,
            kafka_ts_ms=record.kafka_ts_ms,
            key=self._key_tuple(key_values, row, record.topic, record.offset),
            key_values=key_values,
            op=op,
            row=row,
            schema=schema,
            position=self._event_position(op, source),
            source_ts_ms=source.get("ts_ms"),
            ts_ms=payload.get("ts_ms"),
            source=source,
            raw_key=record.key,
            raw_value=record.value,
        )

    def key_columns(self, event: ChangeEvent) -> tuple[str, ...]:
        return self.primary_key or tuple(event.key_values)

    def _tombstone(self, record: KafkaRecord, key_values: dict[str, Any]) -> ChangeEvent:
        return ChangeEvent(
            topic=record.topic,
            partition=record.partition,
            offset=record.offset,
            kafka_ts_ms=record.kafka_ts_ms,
            key=self._key_tuple(key_values, None, record.topic, record.offset),
            key_values=key_values,
            op=OP_TOMBSTONE,
            row=None,
            schema=None,
            position="",
            source_ts_ms=None,
            ts_ms=None,
            source={},
            raw_key=record.key,
            raw_value=None,
        )

    def _event_position(self, op: str, source: dict[str, Any]) -> str:
        if op == "r" and source.get("snapshot") == "incremental":
            # incremental snapshot rows carry no log position (Postgres: lsn null); the
            # runner derives one from their place in the partition (see DERIVED_SUFFIX)
            return ""
        if op in OPS_WITH_AFTER or op == OP_DELETE or source:
            return self._position(source)
        return ""  # t (truncate), m (logical message) without source: carried for counting only

    def _split(self, value: bytes, topic: str, offset: int) -> tuple[bytes | None, Any]:
        """Return (raw schema bytes, parsed payload) without parsing the schema JSON."""
        fast = self._split_without_schema_parse(value)
        if fast is not None:
            return fast
        try:
            document = orjson.loads(value)
        except orjson.JSONDecodeError as exc:
            raise EventError(f"{topic}:{offset}: value is not JSON: {exc}") from None
        if not isinstance(document, dict) or "payload" not in document or "schema" not in document:
            raise EventError(
                f"{topic}:{offset}: message has no schema/payload envelope; "
                "the connector must use JsonConverter with value.converter.schemas.enable=true"
            )
        return orjson.dumps(document["schema"]), document["payload"]

    @staticmethod
    def _split_without_schema_parse(value: bytes) -> tuple[bytes, Any] | None:
        if not (value.startswith(_SCHEMA_PREFIX) and value.endswith(b"}")):
            return None
        mark = value.find(_PAYLOAD_MARK)
        if mark <= 0:
            return None
        try:
            return value[len(_SCHEMA_PREFIX) : mark], orjson.loads(value[mark + len(_PAYLOAD_MARK) : -1])
        except orjson.JSONDecodeError:
            return None  # e.g. a schema containing the payload mark: fall back to a full parse

    def _schema(self, schema_bytes: bytes | None, topic: str, offset: int) -> RowSchema:
        if schema_bytes is None:
            raise EventError(f"{topic}:{offset}: message without schema")
        cached = self._schemas.get(schema_bytes)
        if cached is None:
            try:
                cached = row_schema_from_envelope(orjson.loads(schema_bytes))
            except (SchemaError, orjson.JSONDecodeError) as exc:
                raise EventError(f"{topic}:{offset}: {exc}") from None
            if len(self._schemas) >= _SCHEMA_CACHE_LIMIT:
                self._schemas.clear()
            self._schemas[schema_bytes] = cached
        return cached

    def _key_values(self, key: bytes | None, topic: str, offset: int) -> dict[str, Any]:
        if key is None:
            return {}
        try:
            document = orjson.loads(key)
        except orjson.JSONDecodeError as exc:
            raise EventError(f"{topic}:{offset}: key is not JSON: {exc}") from None
        names: tuple[str, ...] = ()
        if isinstance(document, dict) and "payload" in document and "schema" in document:
            names = wide_decimals(document["schema"])
            document = document["payload"]
        if not isinstance(document, dict):
            raise EventError(f"{topic}:{offset}: key is not a struct")
        return _with_all_digits(document, names, key)

    def _key_tuple(
        self, key_values: dict[str, Any], row: dict[str, Any] | None, topic: str, offset: int
    ) -> tuple[Any, ...]:
        if self.primary_key:
            source = row if row is not None else key_values
            missing = [c for c in self.primary_key if c not in source]
            if missing:
                raise EventError(f"{topic}:{offset}: primary_key column(s) {missing} not in the event")
            return tuple(_hashable(source[c]) for c in self.primary_key)
        if not key_values:
            raise EventError(
                f"{topic}:{offset}: message without a key: the table has no primary key. Give it one, "
                "set message.key.columns on the connector, or primary_key on the table in the job"
            )
        return tuple(_hashable(v) for v in key_values.values())
