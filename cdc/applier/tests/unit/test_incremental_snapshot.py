"""Incremental snapshot rows get a position derived from their place in the partition."""

import types

from cdc_applier.events import DERIVED_SUFFIX
from cdc_applier.runner import Applier

from conftest import Factory


def incremental(factory, key, offset):
    record = factory.record("r", key, {"name": "snap"}, pos=0, offset=offset)
    value = record["value"].replace(b'"snapshot":"false"', b'"snapshot":"incremental"')
    value = value.replace(b'"lsn":0,', b'"lsn":null,')
    return {**record, "value": value}


def test_incremental_rows_follow_the_last_real_position():
    f = Factory()
    events = f.events(
        [
            f.record("u", 1, {"name": "a"}, pos=500, offset=0),
            incremental(f, 2, 1),
            f.record("u", 3, {"name": "b"}, pos=600, offset=2),
            incremental(f, 4, 3),
        ]
    )
    assert events[1].position == ""
    state = types.SimpleNamespace(positions={})
    Applier._derive_positions(None, state, events)
    assert events[1].position == events[0].position + DERIVED_SUFFIX
    assert events[0].position < events[1].position < events[2].position
    assert events[3].position == events[2].position + DERIVED_SUFFIX
    assert state.positions == {0: events[2].position}


def test_without_history_the_row_is_insert_only(caplog):
    f = Factory()
    events = f.events([incremental(f, 2, 0)])
    Applier._derive_positions(None, types.SimpleNamespace(positions={}), events)
    assert events[0].position == "" and "only inserted if missing" in caplog.text


def test_positions_survive_in_commit_metadata(tmp_path):
    import datetime as dt

    from cdc_applier import config as C
    from cdc_applier.batch import prepare
    from cdc_applier.sink import DeltaSink

    f = Factory()
    table = C.TableConfig(name="t", topic="cdc.t", path=str(tmp_path), delete_mode="hard")
    sink = DeltaSink(table, str(tmp_path), {}, C.EngineOptions(), True)
    events = f.events([f.record("c", 1, {"name": "a"}, pos=7)])
    sink.apply(prepare(events, "postgres", ("id",), "hard", dt.datetime.now(dt.UTC)), {0: 0}, {0: events[0].position})
    sink.maintain("compact", 128, (), None)  # later commits without the key are skipped
    assert DeltaSink(table, str(tmp_path), {}, C.EngineOptions(), True).last_positions() == {0: events[0].position}
