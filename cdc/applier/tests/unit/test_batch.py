"""Micro-batch dedup and ordering."""

import datetime as dt

import pytest

from cdc_applier.batch import FLAG_PREFIX, latest_per_key, prepare
from cdc_applier.schema import UNAVAILABLE

from conftest import Factory

NOW = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


@pytest.mark.parametrize("connector", ["postgres", "mysql"])
def test_several_updates_same_key_keep_latest(connector):
    f = Factory(connector)
    events = f.events(
        [
            f.record("c", 1, {"name": "a"}, pos=10),
            f.record("u", 1, {"name": "b"}, pos=20),
            f.record("u", 1, {"name": "c"}, pos=30),
            f.record("c", 2, {"name": "x"}, pos=15),
        ]
    )
    winners = {e.key: e for e in latest_per_key(events)}
    assert winners[(1,)].row["name"] == "c" and winners[(2,)].row["name"] == "x"


def test_position_beats_offset_for_reemitted_duplicates(factory):
    # Debezium restart re-emits an OLD change at a NEWER Kafka offset
    events = factory.events(
        [
            factory.record("u", 1, {"name": "new"}, pos=50, offset=1),
            factory.record("u", 1, {"name": "old"}, pos=40, offset=2),
        ]
    )
    assert latest_per_key(events)[0].row["name"] == "new"


def test_offset_breaks_position_ties(factory):
    events = factory.events(
        [
            factory.record("u", 1, {"name": "a"}, pos=5, offset=1),
            factory.record("u", 1, {"name": "b"}, pos=5, offset=2),
        ]
    )
    assert latest_per_key(events)[0].offset == 2


def test_delete_then_reinsert_in_one_batch(factory):
    events = factory.events(
        [
            factory.record("c", 1, {"name": "a"}, pos=1),
            factory.record("d", 1, {"name": "a"}, pos=2),
            factory.record("tombstone", 1),
            factory.record("c", 1, {"name": "again"}, pos=3),
        ]
    )
    prepared = prepare(events, "postgres", ("id",), "hard", NOW)
    rows = prepared.table.to_pylist()
    assert [(r["id"], r["name"], r["_cdc_op"]) for r in rows] == [(1, "again", "c")]
    assert prepared.stats == {"events": 4, "tombstones": 1, "skipped_ops": 0, "deduplicated": 2}


def test_delete_keeps_only_key_columns_and_soft_flags(factory):
    events = factory.events([factory.record("d", 3, {"name": "", "balance": "1.00"}, pos=9, ts=1_700_000_000_123)])
    row = prepare(events, "postgres", ("id",), "soft", NOW).table.to_pylist()[0]
    assert row["id"] == 3 and row["name"] is None and row["balance"] is None
    assert row["_deleted"] is True and row["_deleted_at"] == row["_cdc_source_ts"]
    assert row["_source"] == "postgres://cdc.t.pg/app/public.t"


def test_unavailable_values_carried_forward_or_flagged(factory):
    events = factory.events(
        [
            factory.record("u", 1, {"note": "big text", "name": "a"}, pos=1),
            factory.record("u", 1, {"note": UNAVAILABLE, "name": "b"}, pos=2),
            factory.record("u", 2, {"note": UNAVAILABLE, "name": "z"}, pos=3),
        ]
    )
    prepared = prepare(events, "postgres", ("id",), "hard", NOW)
    rows = {r["id"]: r for r in prepared.table.to_pylist()}
    assert rows[1]["note"] == "big text" and rows[1]["name"] == "b"
    assert rows[2]["note"] is None and rows[2][FLAG_PREFIX + "note"] is True
    assert rows[1][FLAG_PREFIX + "note"] is False
    assert prepared.flagged == ("note",)


def test_truncate_and_messages_are_counted_not_applied(factory):
    record = factory.record("c", 1, {"name": "a"})
    events = factory.events([record])
    events[0].op = "t"
    prepared = prepare(events, "postgres", ("id",), "hard", NOW)
    assert prepared.table is None and prepared.stats["skipped_ops"] == 1


def test_schema_change_inside_a_batch_unions_columns():
    old = Factory()
    new_fields = old.fields + [{"type": "string", "optional": True, "field": "tier"}]
    new = Factory(fields=new_fields)
    events = old.events([old.record("c", 1, {"name": "a"}, pos=1)]) + new.events(
        [new.record("c", 2, {"name": "b", "tier": "gold"}, pos=2, offset=5)]
    )
    rows = {r["id"]: r for r in prepare(events, "postgres", ("id",), "hard", NOW).table.to_pylist()}
    assert rows[1]["tier"] is None and rows[2]["tier"] == "gold"
