"""What the table already has is never merged again; what it does not have is never left out."""

import datetime as dt
import os
import shutil

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from deltalake import DeltaTable
from fake_kafka import TOPIC, FakeKafka, live_names, run_once, table_rows

from cdc_applier import runner
from cdc_applier.events import DERIVED_SUFFIX
from cdc_applier.metrics import Progress
from cdc_applier.sink import RestoredTableError

START = 1_700_000_000
MERGED = ("inserted", "updated", "deleted")


@pytest.fixture
def kafka(monkeypatch):
    """Rows 1 and 2 changed after an incremental snapshot read them; row 3 is as it was read."""
    topic = FakeKafka()
    monkeypatch.setattr(runner, "Consumer", topic)
    for key in (1, 2, 3):
        topic.add("c", key, pos=10 + key, name="old")
    for key in (1, 2, 3):
        topic.add("r", key, incremental=True, name="old")
    topic.add("u", 1, pos=20, name="new")
    topic.add("d", 2, pos=21)
    topic.add("tombstone", 2)
    return topic


def change_log(folder):
    """Partition, offset and position of every event in it."""
    log = pa.concat_tables(pq.ParquetFile(file).read() for file in (folder / "log").rglob("*.parquet"))
    columns = [log[name].to_pylist() for name in ("_partition", "_offset", "position")]
    return sorted(zip(*columns, strict=True))


def with_log(folder, **table):
    return {"table": {"changelog": {"path": str(folder / "log")}, **table}}


@pytest.mark.parametrize("delete_mode", ["hard", "soft"])
@pytest.mark.parametrize("batch", [1, 4, 100])
def test_a_snapshot_row_that_is_read_again_does_not_come_back(tmp_path, kafka, batch, delete_mode):
    options = {**with_log(tmp_path, delete_mode=delete_mode), "apply": {"max_batch_messages": batch}}
    run_once(tmp_path, **options)
    before, logged = table_rows(tmp_path), change_log(tmp_path)
    assert live_names(tmp_path) == {1: "new", 3: "old"}

    result = run_once(tmp_path, reset=True, **options)

    assert table_rows(tmp_path) == before
    assert result["commits"] == 0 and result["messages"] == 9
    assert result["replayed_skipped"] >= 8  # a batch of nothing but a tombstone leaves no offset in the table
    # logged once more, each with the position it had: not the last one of the table
    assert change_log(tmp_path) == sorted([*logged, *logged])
    assert logged[3][2] == logged[2][2] + DERIVED_SUFFIX


def test_new_messages_are_applied_in_the_same_run(tmp_path, kafka):
    run_once(tmp_path, **with_log(tmp_path))
    kafka.add("r", 3, incremental=True, name="read later")
    kafka.add("c", 4, pos=30, name="four")
    result = run_once(tmp_path, reset=True, **with_log(tmp_path))
    assert live_names(tmp_path) == {1: "new", 3: "read later", 4: "four"}
    assert (result["replayed_skipped"], result["updated"], result["inserted"]) == (9, 1, 1)
    assert table_rows(tmp_path)[3]["_cdc_position"] == f"{21:020d}.{1_700_000_000_000:015d}~"


def test_without_a_change_log_there_is_nothing_to_read_again(tmp_path, kafka):
    run_once(tmp_path)
    result = run_once(tmp_path, reset=True)
    assert result["replayed_skipped"] == 0 and not any(result[name] for name in MERGED)
    assert live_names(tmp_path) == {1: "new", 3: "old"}


def test_a_table_without_offsets_follows_the_group_until_it_is_told_not_to(tmp_path, caplog, kafka):
    kafka.group = {0: 6}
    run_once(tmp_path)
    assert "messages 0..5 are not applied" in caplog.text and "--reset-offsets earliest" in caplog.text
    assert live_names(tmp_path) == {1: "new"}
    shutil.rmtree(tmp_path / "t")
    run_once(tmp_path, reset=True)
    assert live_names(tmp_path) == {1: "new", 3: "old"}


@pytest.mark.parametrize("group", [None, 0, 4, 9])
def test_the_table_decides_where_to_go_on_whatever_the_group_says(tmp_path, kafka, group):
    """9: the table came back from a backup. None, 0 and 4: a new group, or one that was reset."""
    later = kafka.records[0][6:]
    del kafka.records[0][6:]
    run_once(tmp_path)
    assert live_names(tmp_path) == {1: "old", 2: "old", 3: "old"}
    kafka.records[0] += later
    kafka.group = {} if group is None else {0: group}
    run_once(tmp_path)
    assert live_names(tmp_path) == {1: "new", 3: "old"}


@pytest.mark.parametrize("auto_offset_reset", ["earliest", "latest"])
def test_a_partition_that_the_table_does_not_know(tmp_path, caplog, kafka, auto_offset_reset):
    """`earliest` reads it from its start. For `latest` that could be history that the job left out."""
    run_once(tmp_path)
    kafka.add("c", 7, pos=40, name="seven", partition=1)
    kafka.group[1] = 1
    run_once(tmp_path, kafka={"auto_offset_reset": auto_offset_reset})
    warned = "cdc.t[1]: the group is at offset 1" in caplog.text and "messages 0..0 are not" in caplog.text
    assert (7 in live_names(tmp_path), warned) == (
        (True, False) if auto_offset_reset == "earliest" else (False, True)
    )


def restore(folder, version, by):
    """To what a run with one message per commit left after its first ``version`` messages."""
    if by == "time":  # the times of the commit files count: a minute apart
        for file in (folder / "t/_delta_log").glob("*.json"):
            os.utime(file, (START + int(file.stem) * 60,) * 2)
    table = DeltaTable(str(folder / "t"))
    table.restore(
        version if by == "version" else dt.datetime.fromtimestamp(START + version * 60 + 30, dt.UTC)
    )


@pytest.mark.parametrize(
    ("versions", "by"),
    [([5], "version"), ([5], "time"), ([0], "version"), ([7, 5], "version"), ([5, 7], "time")],
)
@pytest.mark.parametrize("reset", [False, True])
def test_a_restored_table_gets_the_later_changes_again(tmp_path, kafka, versions, by, reset):
    options = {**with_log(tmp_path), "apply": {"max_batch_messages": 1}}
    run_once(tmp_path, **options)
    for version in versions:
        restore(tmp_path, version, by)
    assert live_names(tmp_path) != {1: "new", 3: "old"}

    run_once(tmp_path, reset=reset, **options)

    assert live_names(tmp_path) == {1: "new", 3: "old"}
    again = run_once(tmp_path, **options)
    assert not any(again[name] for name in MERGED)


def test_a_restored_version_that_is_gone_stops_the_applier(tmp_path, kafka):
    run_once(tmp_path, apply={"max_batch_messages": 1})
    restore(tmp_path, 5, "version")
    for version in range(6):
        (tmp_path / "t/_delta_log" / f"{version:020d}.json").unlink()
    with pytest.raises(RestoredTableError, match="rebuild the table"):
        run_once(tmp_path)


@pytest.mark.parametrize("auto_offset_reset", ["earliest", "latest"])
def test_messages_that_left_the_topic_are_named(tmp_path, caplog, kafka, auto_offset_reset):
    later = kafka.records[0][3:]
    del kafka.records[0][3:]
    run_once(tmp_path)
    kafka.records[0] += later
    kafka.low = {0: 6}
    run_once(tmp_path, kafka={"auto_offset_reset": auto_offset_reset})
    assert "messages 3..5 left the topic" in caplog.text
    assert live_names(tmp_path) == {1: "new", 3: "old"}


def test_what_is_read_again_is_no_lag(tmp_path, monkeypatch, kafka):
    options = with_log(tmp_path)
    run_once(tmp_path, **options)
    kafka.add("c", 4, pos=30, name="four")
    backlog, waiting = [], []
    monkeypatch.setattr(
        Progress, "set_backlog", lambda _self, _topic, _partition, count: backlog.append(count)
    )
    monkeypatch.setattr(Progress, "received", lambda _self, topic, _time: waiting.append(topic))
    monkeypatch.setattr(Progress, "flushed", lambda _self, counts: waiting.append(counts))
    run_once(tmp_path, reset=True, **options)
    assert backlog[0] == 1 and backlog[-1] == 0
    assert waiting == [TOPIC, {TOPIC: 1}]
