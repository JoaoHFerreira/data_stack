"""Delta sink semantics on a local table (no external service)."""

import datetime as dt
from decimal import Decimal

import pytest
from deltalake import DeltaTable

from cdc_applier.batch import prepare
from cdc_applier.config import EngineOptions, TableConfig
from cdc_applier.schema import UNAVAILABLE
from cdc_applier.sink import DeltaSink, SchemaChangeError

from conftest import Factory, base64_of

NOW = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


def make_sink(path, delete_mode="hard", guard=True, partition_by=()):
    table = TableConfig(
        name="t", topic="cdc.t", path=str(path), delete_mode=delete_mode, partition_by=partition_by
    )
    return DeltaSink(table, str(path), {}, EngineOptions(), guard)


def apply(sink, events, offsets=None, mode=None):
    prepared = prepare(events, "postgres", ("id",), mode or sink.cfg.delete_mode, NOW)
    offsets = offsets or {0: max(e.offset for e in events)}
    return sink.apply(prepared, offsets)


def rows(path, active_only=False):
    data = DeltaTable(str(path)).to_pyarrow_dataset().to_table().to_pylist()
    if active_only:
        data = [r for r in data if not r.get("_deleted")]
    return {r["id"]: r for r in data}


def test_upserts_hard_deletes_and_offsets(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    apply(
        sink,
        f.events(
            [
                f.record("r", 1, {"name": "a", "balance": "1.50"}, pos=1),
                f.record("r", 2, {"name": "b"}, pos=1),
                f.record("r", 3, {"name": "c"}, pos=1),
            ]
        ),
    )
    result = apply(
        sink,
        f.events(
            [
                f.record("u", 1, {"name": "a2", "balance": "2.00"}, pos=5),
                f.record("d", 2, {}, pos=6),
                f.record("c", 4, {"name": "d"}, pos=7),
            ]
        ),
    )
    assert (result.inserted, result.updated, result.deleted) == (1, 1, 1)
    data = rows(tmp_path / "t")
    assert sorted(data) == [1, 3, 4]
    assert data[1]["name"] == "a2" and data[1]["balance"] == Decimal("2.00") and data[1]["_cdc_op"] == "u"
    assert sink.applied_offset(0) == 5 and sink.applied_offset(1) is None


def test_soft_delete_and_reinsert(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t", "soft")
    apply(sink, f.events([f.record("c", 1, {"name": "a"}, pos=1), f.record("c", 2, {"name": "b"}, pos=1)]))
    apply(
        sink,
        f.events([f.record("d", 1, {"name": ""}, pos=5, ts=1_700_000_000_500), f.record("d", 9, {}, pos=5)]),
    )
    data = rows(tmp_path / "t")
    assert data[1]["_deleted"] is True and data[1]["name"] == "a"  # last known values kept
    assert data[1]["_deleted_at"] == dt.datetime(2023, 11, 14, 22, 13, 20, 500000, tzinfo=dt.UTC)
    assert data[9]["_deleted"] is True  # delete of a row never seen is remembered
    assert data[2]["_deleted"] is False and data[2]["_deleted_at"] is None
    apply(sink, f.events([f.record("c", 1, {"name": "back"}, pos=9)]))
    data = rows(tmp_path / "t")
    assert data[1]["_deleted"] is False and data[1]["_deleted_at"] is None and data[1]["name"] == "back"
    # a stale replay of the delete cannot undo the re-insert
    apply(sink, f.events([f.record("d", 1, {}, pos=5)]))
    assert rows(tmp_path / "t")[1]["_deleted"] is False


def test_replaying_a_batch_is_a_no_op(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    batch = [
        f.record("c", 1, {"name": "a"}, pos=1),
        f.record("u", 1, {"name": "b"}, pos=2),
        f.record("c", 2, {"name": "x"}, pos=3),
    ]
    apply(sink, f.events(batch))
    before = rows(tmp_path / "t")
    result = apply(sink, f.events(batch))
    assert (result.inserted, result.updated, result.deleted, result.unchanged) == (0, 0, 0, 2)
    assert rows(tmp_path / "t") == before


def test_position_guard_rejects_stale_events(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    apply(sink, f.events([f.record("u", 1, {"name": "new"}, pos=50)]))
    result = apply(sink, f.events([f.record("u", 1, {"name": "old"}, pos=40)]))
    assert result.unchanged == 1 and rows(tmp_path / "t")[1]["name"] == "new"
    unguarded = make_sink(tmp_path / "t", guard=False)
    apply(unguarded, f.events([f.record("u", 1, {"name": "old"}, pos=40)]))
    assert rows(tmp_path / "t")[1]["name"] == "old"


def test_txn_version_never_goes_backwards(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    apply(sink, f.events([f.record("c", 1, {"name": "a"}, pos=1)]), offsets={0: 100})
    apply(sink, f.events([f.record("c", 2, {"name": "a"}, pos=2)]), offsets={0: 7})
    assert sink.applied_offset(0) == 100


def test_new_nullable_column_is_added(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    apply(sink, f.events([f.record("c", 1, {"name": "a"}, pos=1)]))
    g = Factory(fields=f.fields + [{"type": "int32", "optional": True, "field": "tier"}])
    apply(sink, g.events([g.record("c", 2, {"name": "b", "tier": 3}, pos=2)]))
    data = rows(tmp_path / "t")
    assert data[1]["tier"] is None and data[2]["tier"] == 3


def test_incompatible_type_change_fails(tmp_path):
    base = Factory()
    f = Factory(fields=base.fields + [{"type": "int32", "optional": True, "field": "tier"}])
    sink = make_sink(tmp_path / "t")
    apply(sink, f.events([f.record("c", 1, {"tier": 1}, pos=1)]))
    g = Factory(fields=base.fields + [{"type": "string", "optional": True, "field": "tier"}])
    apply(sink, g.events([g.record("c", 2, {"tier": "7"}, pos=2)]))  # castable: fine
    with pytest.raises(SchemaChangeError, match="tier"):
        apply(sink, g.events([g.record("c", 3, {"tier": "gold"}, pos=3)]))


def test_unavailable_toast_value_keeps_stored_value(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    apply(sink, f.events([f.record("c", 1, {"name": "a", "note": "x" * 5000}, pos=1)]))
    apply(sink, f.events([f.record("u", 1, {"name": "b", "note": UNAVAILABLE}, pos=2)]))
    data = rows(tmp_path / "t")
    assert data[1]["note"] == "x" * 5000 and data[1]["name"] == "b"


def test_maintenance_compacts_and_vacuums(tmp_path):
    f, sink = Factory(), make_sink(tmp_path / "t")
    for i in range(6):
        apply(sink, f.events([f.record("c", i, {"name": str(i)}, pos=i + 1)]))
    before = rows(tmp_path / "t")
    result = sink.maintain("zorder", 128, ("id",), 0)
    assert result["files_removed"] >= 2 and result["files_vacuumed"] >= 1
    assert rows(tmp_path / "t") == before


@pytest.mark.parametrize("delete_mode", ["hard", "soft"])
def test_a_partition_column_outside_the_key(tmp_path, delete_mode):
    f, sink = Factory(), make_sink(tmp_path / "t", delete_mode, partition_by=("name",))
    rows_before = [f.record("c", key, {"name": "x"}, pos=1) for key in (1, 2, 3)]
    apply(sink, f.events([*rows_before, f.record("c", 4, {"name": None}, pos=1)]))
    changes = [
        f.record("u", 1, {"name": "y"}, pos=5),  # moves to another partition
        f.record("d", 2, {"name": ""}, pos=6),  # does not say in which partition the row is
        f.record("u", 3, {"name": "x", "note": "n"}, pos=7),  # stays
        f.record("u", 4, {"name": None, "note": "n"}, pos=8),  # a partition without a value
    ]
    result = apply(sink, f.events(changes))
    assert result.inserted == 0 and result.updated + result.deleted == 4
    live = rows(tmp_path / "t", active_only=True)
    assert {key: (row["name"], row["note"]) for key, row in live.items()} == {
        1: ("y", None),
        3: ("x", "n"),
        4: (None, "n"),
    }
    stored = DeltaTable(str(tmp_path / "t")).to_pyarrow_dataset().count_rows()
    assert stored == (3 if delete_mode == "hard" else 4)


WIDE = {
    "type": "bytes",
    "optional": True,
    "name": "org.apache.kafka.connect.data.Decimal",
    "parameters": {"scale": "10", "connect.decimal.precision": "38"},
    "field": "wide",
}


def test_a_decimal_does_not_become_a_rounded_float(tmp_path):
    base = Factory()
    f = Factory(fields=[*base.fields, {"type": "double", "optional": True, "field": "wide"}])
    g = Factory(fields=[*base.fields, WIDE])
    sink = make_sink(tmp_path / "t")
    apply(sink, f.events([f.record("c", 1, {"wide": 0.5}, pos=1)]))
    apply(sink, g.events([g.record("u", 1, {"wide": base64_of(-15 * 10**9)}, pos=2)]))
    assert rows(tmp_path / "t")[1]["wide"] == -1.5
    with pytest.raises(SchemaChangeError, match="wide"):
        apply(sink, g.events([g.record("u", 1, {"wide": base64_of(10**37 + 1)}, pos=3)]))
