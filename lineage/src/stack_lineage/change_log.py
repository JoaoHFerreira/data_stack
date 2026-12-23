"""The change events that the CDC applier kept for one topic (cdc/CDC_SPEC.md, "Change log").

An event can be there more than once: a batch that was applied again after a crash is logged again.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Context, Decimal
from functools import cached_property
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from stack_lineage.errors import UnresolvedError
from stack_lineage.lake import LakeDataset, LakeFile

DELETE = "d"
INSERT = "c"
_APPLIED = ("c", "u", "r", DELETE)  # the applier skips the others, such as tombstones
_DATE_FOLDER = "_ingest_date"
_TIMESTAMP = pa.timestamp("us", tz="UTC")
# Never the column `value`: it is the whole row, and only `kept_columns` needs it, for one event.
_SCHEMA = pa.schema(
    [
        ("_topic", pa.string()),
        ("_partition", pa.int32()),
        ("_offset", pa.int64()),
        ("op", pa.string()),
        ("position", pa.string()),
        ("source_ts", _TIMESTAMP),
        ("key", pa.string()),
        ("_ingested_at", _TIMESTAMP),
    ]
)
_VALUE_SCHEMA = pa.schema(
    [*(_SCHEMA.field(name) for name in ("_topic", "_partition", "_offset")), pa.field("value", pa.string())]
)
# A value that JSON can only write in one way, so that a search in the text of the key finds it.
_PLAIN_TEXT = re.compile(r"^[A-Za-z0-9 _.:-]+$")
# What Debezium sends for a large value that the change did not touch: as text, and as bytes in base64.
_UNCHANGED = "__debezium_unavailable_value"
_UNCHANGED_FORMS = (_UNCHANGED, base64.b64encode(_UNCHANGED.encode()).decode())
_EPOCH = dt.date(1970, 1, 1)
_DECIMAL = "org.apache.kafka.connect.data.Decimal"
# Python rounds every calculation with a Decimal to the 28 digits of its default context.
_EXACT = Context(prec=MAX_PREC, Emax=MAX_EMAX, Emin=MIN_EMIN)


@dataclass(frozen=True)
class Change:
    """One change event. ``position`` is None when the source gave it none."""

    partition: int
    offset: int
    op: str
    position: str | None
    source_ts: dt.datetime | None
    key: tuple[tuple[str, Any], ...]
    copies: tuple[tuple[dt.datetime, LakeFile], ...]  # when it was logged, and where

    @property
    def order(self) -> tuple[str, int]:
        """As the applier orders the changes of a key."""
        return (self.position or "", self.offset)

    def copy_of(self, batch: dt.datetime | None) -> LakeFile | None:
        """The file that holds it, when the batch of that time read it."""
        return dict(self.copies).get(batch) if batch else None


class ChangeLog:
    def __init__(self, dataset: LakeDataset, topic: str):
        self._lake = dataset
        self._topic = topic
        self.dataset = dataset.dataset

    @cached_property
    def _files(self) -> list[LakeFile]:
        return self._lake.all_files()

    @property
    def starts(self) -> str | None:
        """The day of its oldest file, None when it has no files."""
        return min((file.partitions.get(_DATE_FOLDER) or "" for file in self._files), default=None)

    def changes_of(self, key: Mapping[str, Any]) -> list[Change]:
        """The changes that the applier applied to the rows with these key values, the oldest first.

        Raises :class:`UnresolvedError` when the messages cannot be searched by ``key``.
        """
        missing = [name for name in key if name not in self.key_columns] if self.key_columns else []
        if missing:
            named = ", ".join(self.key_columns)
            raise UnresolvedError(f"{missing[0]} is not part of the key of its messages ({named})")
        condition = pc.field("_topic") == self._topic
        for value in key.values():
            text = _text_in_json(value)
            if text is not None:
                condition &= pc.match_substring(pc.field("key"), text)
        return [change for change in self._changes(condition) if _has(dict(change.key), key)]

    @cached_property
    def key_columns(self) -> tuple[str, ...]:
        """The columns of the key in the newest file, none when there is no file."""
        condition = (pc.field("_topic") == self._topic) & pc.field("key").is_valid()
        for file in reversed(self._files):
            for _, row in self._lake.rows([file], _SCHEMA, condition):
                return tuple(name for name, _ in _parse_key(row["key"]))
        return ()

    def other_half(self, change: Change) -> tuple[Change, ...]:
        """The insert behind a delete at the same place in the source's log, or the delete behind an insert.

        Debezium sends a change of a primary key as these two, with the same source position.
        """
        opposite = {DELETE: INSERT, INSERT: DELETE}.get(change.op)
        if opposite is None or change.position is None:
            return ()
        condition = (
            (pc.field("_topic") == self._topic)
            & (pc.field("position") == change.position)
            & (pc.field("op") == opposite)
        )
        return tuple(other for other in self._changes(condition) if other.key != change.key)

    def kept_columns(self, change: Change) -> tuple[str, ...]:
        """The columns that the event does not carry, because the source did not change them."""
        condition = (
            (pc.field("_topic") == self._topic)
            & (pc.field("_partition") == change.partition)
            & (pc.field("_offset") == change.offset)
        )
        for _, row in self._lake.rows([change.copies[-1][1]], _VALUE_SCHEMA, condition):
            after = _payload(row["value"]).get("after") or {}
            return tuple(name for name, value in after.items() if _is_unchanged(value))
        return ()

    def _changes(self, condition: pc.Expression) -> list[Change]:
        found: dict[Change, list[tuple[dt.datetime, LakeFile]]] = {}
        for file, row in self._lake.rows(self._files, _SCHEMA, condition):
            if row["op"] not in _APPLIED or row["key"] is None:
                continue
            place = (row["_partition"], row["_offset"], row["op"], row["position"], row["source_ts"])
            change = Change(*place, key=_parse_key(row["key"]), copies=())
            found.setdefault(change, []).append((row["_ingested_at"], file))
        changes = [
            Change(**{**vars(change), "copies": tuple(sorted(copies, key=lambda copy: copy[0]))})
            for change, copies in found.items()
        ]
        return sorted(changes, key=lambda change: change.order)


def _has(key: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    """A value of another type would never be equal, and "no change found" would be a wrong answer."""
    for name, value in wanted.items():
        if type(key.get(name, value)) is not type(value):
            raise UnresolvedError(f"the change log writes {name} as another type than the table")
    return wanted.items() <= key.items()


def _text_in_json(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value if isinstance(value, str) and _PLAIN_TEXT.match(value) else None


def _payload(text: str, parse_float: Callable[[str], Any] | None = None) -> Mapping[str, Any]:
    document = json.loads(text, parse_float=parse_float)
    has_schema = isinstance(document, dict) and "payload" in document and "schema" in document
    payload = document["payload"] if has_schema else document
    return payload if isinstance(payload, dict) else {}


def _is_unchanged(value: Any) -> bool:
    if isinstance(value, list) and len(value) == 1:
        return _is_unchanged(value[0])
    return isinstance(value, str) and value in _UNCHANGED_FORMS


def _parse_key(text: str) -> tuple[tuple[str, Any], ...]:
    """The values of a message key as the table holds them."""
    document = json.loads(text)
    schema = document.get("schema") if isinstance(document, dict) else None
    fields: Iterable[Mapping[str, Any]] = (schema or {}).get("fields") or ()
    kinds = {field.get("field"): field for field in fields}
    values = _payload(text)
    # decimal.format=NUMERIC of the converter: a float has lost digits, so those are read from the text.
    floats = [
        name
        for name, value in values.items()
        if isinstance(value, float) and kinds.get(name, {}).get("name") == _DECIMAL
    ]
    if floats:
        exact = _payload(text, Decimal)
        values = {**values, **{name: exact[name] for name in floats}}
    return tuple((name, _decoded(name, value, kinds.get(name))) for name, value in values.items())


def _decoded(name: str, value: Any, field: Mapping[str, Any] | None) -> Any:
    """Debezium writes some types as another one; the applier's `schema.py` turns them back."""
    kind = (field or {}).get("name")
    if isinstance(value, dict | list):
        raise UnresolvedError(f"this tool does not read a nested key column, such as {name}")
    if value is None or kind is None:
        return value
    if kind not in _DECODERS:
        raise UnresolvedError(f"this tool does not read a key column of type {kind}, such as {name}")
    return _DECODERS[kind](value, (field or {}).get("parameters") or {})


def _decimal(value: Any, parameters: Mapping[str, str]) -> Decimal:
    if not isinstance(value, str):  # decimal.format=NUMERIC of the converter
        return Decimal(value)
    unscaled = int.from_bytes(base64.b64decode(value), "big", signed=True)
    return Decimal(unscaled).scaleb(-int(parameters.get("scale", 0)), _EXACT)


def _date(value: int, _: Mapping[str, str]) -> dt.date:
    return _EPOCH + dt.timedelta(days=value)


def _same(value: Any, _: Mapping[str, str]) -> Any:
    return value


_DECODERS: Mapping[str, Callable[[Any, Mapping[str, str]], Any]] = {
    "io.debezium.data.Uuid": _same,
    "io.debezium.data.Enum": _same,
    _DECIMAL: _decimal,
    "io.debezium.time.Date": _date,
    "org.apache.kafka.connect.data.Date": _date,
}
