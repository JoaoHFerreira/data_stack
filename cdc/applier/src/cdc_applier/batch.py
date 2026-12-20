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

from cdc_applier import config as C
from cdc_applier.events import ChangeEvent
from cdc_applier.schema import TIMESTAMP, is_unavailable

FLAG_PREFIX = "__unavailable__"


@dataclass
class Prepared:
    table: pa.Table | None  # MERGE source (None: nothing to apply)
    key_columns: tuple[str, ...]
    flagged: tuple[str, ...]  # columns with unavailable values
    business_columns: tuple[str, ...]
    stats: dict[str, int] = field(default_factory=dict)


def latest_per_key(events: Sequence[ChangeEvent]) -> list[ChangeEvent]:
    """One event per key: the latest by source position, then Kafka offset."""
    groups: dict[tuple[Any, ...], list[ChangeEvent]] = {}
    for event in events:
        groups.setdefault(event.key, []).append(event)
    winners = []
    for chain in groups.values():
        chain.sort(key=ChangeEvent.sort_key)
        winner = chain[-1]
        if not winner.is_delete and winner.row and any(is_unavailable(v) for v in winner.row.values()):
            winner = _carry_forward(chain)
        winners.append(winner)
    return winners


def _carry_forward(chain: list[ChangeEvent]) -> ChangeEvent:
    winner = chain[-1]
    row = dict(winner.row or {})
    for name, value in list(row.items()):
        if not is_unavailable(value):
            continue
        for earlier in reversed(chain[:-1]):
            if earlier.is_delete or earlier.row is None:
                break
            candidate = earlier.row.get(name)
            if not is_unavailable(candidate) and name in earlier.row:
                row[name] = candidate
                break
    copy = ChangeEvent(**{**winner.__dict__, "row": row})
    return copy


def source_label(connector: str, source: dict[str, Any]) -> str:
    table = f"{source['schema']}.{source['table']}" if source.get("schema") else source.get("table", "")
    return f"{connector}://{source.get('name', '')}/{source.get('db', '')}/{table}"


def prepare(
    events: Sequence[ChangeEvent],
    connector: str,
    key_columns: tuple[str, ...],
    delete_mode: str,
    processed_at: dt.datetime,
) -> Prepared:
    """Events of ONE table (already filtered of replays) -> MERGE source table."""
    stats = {"events": len(events), "tombstones": 0, "skipped_ops": 0}
    data = []
    for event in events:
        if event.is_tombstone:
            stats["tombstones"] += 1
        elif event.op in ("c", "u", "r", "d"):
            data.append(event)
        else:
            stats["skipped_ops"] += 1
    winners = latest_per_key(data)
    stats["deduplicated"] = len(data) - len(winners)
    if not winners:
        return Prepared(None, key_columns, (), (), stats)

    by_schema: dict[int, list[ChangeEvent]] = {}
    schemas = {}
    for event in winners:
        by_schema.setdefault(id(event.schema), []).append(event)
        schemas[id(event.schema)] = event.schema

    parts, flagged, business = [], set(), []
    for schema_id, group in by_schema.items():
        schema = schemas[schema_id]
        assert schema is not None
        arrays, names = [], []
        for column in schema.columns:
            if column.name in C.RESERVED_COLUMNS:
                raise ValueError(f"source column {column.name!r} collides with an applier metadata column")
            if column.name not in business:
                business.append(column.name)
            values, flags = [], []
            for event in group:
                row = event.row or {}
                if event.is_delete and column.name not in key_columns:
                    value = None  # before-images of deletes are not reliable (REPLICA IDENTITY DEFAULT)
                elif event.is_delete and column.name not in row:
                    value = event.key_values.get(column.name)
                else:
                    value = row.get(column.name)
                if is_unavailable(value):
                    flags.append(True)
                    value = None
                else:
                    flags.append(False)
                values.append(value)
            arrays.append(column.build(values))
            names.append(column.name)
            if any(flags):
                flagged.add(column.name)
                arrays.append(pa.array(flags, type=pa.bool_()))
                names.append(FLAG_PREFIX + column.name)
        n = len(group)
        source_ts = [e.source_ts_ms for e in group]
        meta = {
            C.META_SOURCE: pa.array([source_label(connector, e.source) for e in group], pa.string()),
            C.META_PROCESSED_AT: pa.array([processed_at] * n, TIMESTAMP),
            C.META_OP: pa.array([e.op for e in group], pa.string()),
            C.META_POSITION: pa.array([e.position for e in group], pa.string()),
            C.META_SOURCE_TS: pa.array(source_ts, pa.int64()).cast(pa.timestamp("ms", tz="UTC")).cast(TIMESTAMP),
        }
        if delete_mode == "soft":
            meta[C.META_DELETED] = pa.array([e.is_delete for e in group], pa.bool_())
            meta[C.META_DELETED_AT] = (
                pa.array([ts if e.is_delete else None for e, ts in zip(group, source_ts, strict=True)], pa.int64())
                .cast(pa.timestamp("ms", tz="UTC"))
                .cast(TIMESTAMP)
            )
        for name, array in meta.items():
            names.append(name)
            arrays.append(array)
        parts.append(pa.Table.from_arrays(arrays, names=names))

    table = parts[0] if len(parts) == 1 else pa.concat_tables(parts, promote_options="permissive")
    for name in flagged:  # groups without the flag column got NULLs
        flag = FLAG_PREFIX + name
        index = table.schema.get_field_index(flag)
        table = table.set_column(index, flag, table[flag].fill_null(False))
    missing = [c for c in key_columns if c not in table.column_names]
    if missing:
        raise ValueError(f"primary key column(s) {missing} are not columns of the table")
    return Prepared(table, key_columns, tuple(sorted(flagged)), tuple(business), stats)
