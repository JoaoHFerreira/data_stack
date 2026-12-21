"""Micro-batch preparation: dedup by primary key and build the MERGE source table.

Dedup keeps, for each key, the event with the greatest ``(position, kafka offset)``.
Unchanged TOASTed values (``__debezium_unavailable_value``) of the winner are filled from
an earlier event of the same key in the batch when there is one; the rest become NULL
plus a boolean ``__unavailable__<column>`` flag, and the MERGE keeps the stored value.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa

from cdc_applier.config import (
    META_DELETED,
    META_DELETED_AT,
    META_OP,
    META_POSITION,
    META_PROCESSED_AT,
    META_SOURCE,
    META_SOURCE_TS,
    RESERVED_COLUMNS,
)
from cdc_applier.events import ChangeEvent
from cdc_applier.schema import TIMESTAMP, Column, RowSchema, is_unavailable

FLAG_PREFIX = "__unavailable__"
APPLIED_OPS = ("c", "u", "r", "d")


@dataclass
class Prepared:
    table: pa.Table | None  # MERGE source (None: nothing to apply)
    key_columns: tuple[str, ...]
    flagged: tuple[str, ...]  # columns with unavailable values
    business_columns: tuple[str, ...]
    stats: dict[str, int] = field(default_factory=dict)


def latest_per_key(events: Sequence[ChangeEvent]) -> list[ChangeEvent]:
    """One event per key: the latest by source position, then Kafka offset."""
    chains: dict[tuple[Any, ...], list[ChangeEvent]] = {}
    for event in events:
        chains.setdefault(event.key, []).append(event)
    return [_chain_winner(chain) for chain in chains.values()]


def _chain_winner(chain: list[ChangeEvent]) -> ChangeEvent:
    chain.sort(key=ChangeEvent.sort_key)
    winner = chain[-1]
    if winner.is_delete or not winner.row or not any(is_unavailable(v) for v in winner.row.values()):
        return winner
    row = dict(winner.row)
    for name, value in row.items():
        if is_unavailable(value):
            row[name] = _earlier_available_value(chain, name, value)
    return ChangeEvent(**{**winner.__dict__, "row": row})


def _earlier_available_value(chain: list[ChangeEvent], name: str, unavailable: Any) -> Any:
    for earlier in reversed(chain[:-1]):
        if earlier.is_delete or earlier.row is None:
            return unavailable
        candidate = earlier.row.get(name)
        if name in earlier.row and not is_unavailable(candidate):
            return candidate
    return unavailable


def source_label(connector: str, source: dict[str, Any]) -> str:
    table = f"{source['schema']}.{source['table']}" if source.get("schema") else source.get("table", "")
    return f"{connector}://{source.get('name', '')}/{source.get('db', '')}/{table}"


def _utc_timestamps(epoch_ms: list[int | None]) -> pa.Array:
    return pa.array(epoch_ms, pa.int64()).cast(pa.timestamp("ms", tz="UTC")).cast(TIMESTAMP)


def prepare(
    events: Sequence[ChangeEvent],
    connector: str,
    key_columns: tuple[str, ...],
    delete_mode: str,
    processed_at: dt.datetime,
) -> Prepared:
    """Events of ONE table (already filtered of replays) -> MERGE source table."""
    return MergeSourceBuilder(connector, key_columns, delete_mode, processed_at).build(events)


class MergeSourceBuilder:
    def __init__(
        self, connector: str, key_columns: tuple[str, ...], delete_mode: str, processed_at: dt.datetime
    ) -> None:
        self.connector = connector
        self.key_columns = key_columns
        self.delete_mode = delete_mode
        self.processed_at = processed_at
        self.flagged: set[str] = set()
        self.business_columns: list[str] = []

    def build(self, events: Sequence[ChangeEvent]) -> Prepared:
        stats = {"events": len(events), "tombstones": 0, "skipped_ops": 0}
        applicable = []
        for event in events:
            if event.is_tombstone:
                stats["tombstones"] += 1
            elif event.op in APPLIED_OPS:
                applicable.append(event)
            else:
                stats["skipped_ops"] += 1
        winners = latest_per_key(applicable)
        stats["deduplicated"] = len(applicable) - len(winners)
        if not winners:
            return Prepared(None, self.key_columns, (), (), stats)
        table = self._fill_missing_flags(self._concat(self._tables_per_schema(winners)))
        missing = [c for c in self.key_columns if c not in table.column_names]
        if missing:
            raise ValueError(f"primary key column(s) {missing} are not columns of the table")
        return Prepared(
            table, self.key_columns, tuple(sorted(self.flagged)), tuple(self.business_columns), stats
        )

    def _tables_per_schema(self, winners: list[ChangeEvent]) -> list[pa.Table]:
        groups: dict[int, list[ChangeEvent]] = {}
        for event in winners:
            groups.setdefault(id(event.schema), []).append(event)
        return [self._group_table(group) for group in groups.values()]

    def _group_table(self, group: list[ChangeEvent]) -> pa.Table:
        schema = group[0].schema
        assert isinstance(schema, RowSchema)
        columns: dict[str, pa.Array] = {}
        for column in schema.columns:
            columns.update(self._business_arrays(column, group))
        columns.update(self._metadata_arrays(group))
        return pa.Table.from_arrays(list(columns.values()), names=list(columns))

    def _business_arrays(self, column: Column, group: list[ChangeEvent]) -> dict[str, pa.Array]:
        if column.name in RESERVED_COLUMNS:
            raise ValueError(f"source column {column.name!r} collides with an applier metadata column")
        if column.name not in self.business_columns:
            self.business_columns.append(column.name)
        raw = [self._column_value(event, column.name) for event in group]
        flags = [is_unavailable(value) for value in raw]
        values = [None if flag else value for value, flag in zip(raw, flags, strict=True)]
        arrays = {column.name: column.build(values)}
        if any(flags):
            self.flagged.add(column.name)
            arrays[FLAG_PREFIX + column.name] = pa.array(flags, type=pa.bool_())
        return arrays

    def _column_value(self, event: ChangeEvent, name: str) -> Any:
        row = event.row or {}
        if not event.is_delete:
            return row.get(name)
        if name not in self.key_columns:
            return None  # before-images of deletes are not reliable (REPLICA IDENTITY DEFAULT)
        return row[name] if name in row else event.key_values.get(name)

    def _metadata_arrays(self, group: list[ChangeEvent]) -> dict[str, pa.Array]:
        source_ts = [e.source_ts_ms for e in group]
        arrays = {
            META_SOURCE: pa.array([source_label(self.connector, e.source) for e in group], pa.string()),
            META_PROCESSED_AT: pa.array([self.processed_at] * len(group), TIMESTAMP),
            META_OP: pa.array([e.op for e in group], pa.string()),
            META_POSITION: pa.array([e.position for e in group], pa.string()),
            META_SOURCE_TS: _utc_timestamps(source_ts),
        }
        if self.delete_mode == "soft":
            deleted_at = [ts if e.is_delete else None for e, ts in zip(group, source_ts, strict=True)]
            arrays[META_DELETED] = pa.array([e.is_delete for e in group], pa.bool_())
            arrays[META_DELETED_AT] = _utc_timestamps(deleted_at)
        return arrays

    @staticmethod
    def _concat(parts: list[pa.Table]) -> pa.Table:
        return parts[0] if len(parts) == 1 else pa.concat_tables(parts, promote_options="permissive")

    def _fill_missing_flags(self, table: pa.Table) -> pa.Table:
        for name in self.flagged:  # groups without the flag column got NULLs
            flag = FLAG_PREFIX + name
            table = table.set_column(table.schema.get_field_index(flag), flag, table[flag].fill_null(False))
        return table
