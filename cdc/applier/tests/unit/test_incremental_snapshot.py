"""Incremental snapshot rows get a position derived from their place in the partition."""

import datetime as dt

from cdc_applier.batch import prepare
from cdc_applier.config import EngineOptions, TableConfig
from cdc_applier.events import DERIVED_SUFFIX
from cdc_applier.runner import PartitionPositions
from cdc_applier.sink import DeltaSink

from conftest import Factory


def incremental(factory, key):
    record = factory.record("r", key, {"name": "snap"}, pos=0)
    value = record["value"].replace(b'"snapshot":"false"', b'"snapshot":"incremental"')
    value = value.replace(b'"lsn":0,', b'"lsn":null,')
    return {**record, "value": value}


def test_incremental_rows_follow_the_last_real_position():
    f = Factory()
    events = f.events(
        [
            f.record("u", 1, {"name": "a"}, pos=500),
            incremental(f, 2),
            f.record("u", 3, {"name": "b"}, pos=600),
            incremental(f, 4),
        ]
    )
    assert events[1].position == ""
    positions = PartitionPositions({})
    positions.derive(events)
    assert events[1].position == events[0].position + DERIVED_SUFFIX
    assert events[0].position < events[1].position < events[2].position
    assert events[3].position == events[2].position + DERIVED_SUFFIX
    assert positions.last == {0: events[2].position}


def test_without_history_the_row_is_insert_only(caplog):
    f = Factory()
    events = f.events([incremental(f, 2)])
    PartitionPositions({}).derive(events)
    assert events[0].position == "" and "only inserted if missing" in caplog.text


def test_positions_survive_in_commit_metadata(tmp_path):
    f = Factory()
    table = TableConfig(name="t", topic="cdc.t", path=str(tmp_path), delete_mode="hard")
    sink = DeltaSink(table, str(tmp_path), {}, EngineOptions(), True)
    events = f.events([f.record("c", 1, {"name": "a"}, pos=7)])
    sink.apply(
        prepare(events, "postgres", ("id",), "hard", dt.datetime.now(dt.UTC)), {0: 0}, {0: events[0].position}
    )
    sink.maintain("compact", 128, (), None)  # later commits without the key are skipped
    assert DeltaSink(table, str(tmp_path), {}, EngineOptions(), True).last_positions() == {
        0: events[0].position
    }
