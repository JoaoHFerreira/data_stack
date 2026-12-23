"""A table with several partitions after a RESTORE: every partition goes on from the restored rows.

Every run here makes one commit per message, so a run that sees one message stops after its first commit.
"""

import pytest
from deltalake import DeltaTable
from fake_kafka import FakeKafka, live_names, run_once, table_sink

from cdc_applier import runner
from cdc_applier.sink import DeltaSink, RestoredTableError

ONE = {"apply": {"max_batch_messages": 1}}
BOTH_OLD, ONLY_ONE = 2, 1  # table versions: 0 is the empty table


@pytest.fixture
def kafka(monkeypatch):
    """Row 1 is in partition 0 and row 2 in partition 1; both were created, then changed."""
    topic = FakeKafka()
    monkeypatch.setattr(runner, "Consumer", topic)
    topic.add("c", 1, pos=1, name="old", partition=0)
    topic.add("c", 2, pos=2, name="old", partition=1)
    return topic


@pytest.fixture
def restored(tmp_path, kafka):
    """Restores the table to a version; ``kafka`` then has a change of both rows that it lost."""

    def restore(version):
        run_once(tmp_path, **ONE)
        for key, partition in ((1, 0), (2, 1)):
            kafka.add("u", key, pos=key + 2, name="new", partition=partition)
        run_once(tmp_path, **ONE)
        assert live_names(tmp_path) == {1: "new", 2: "new"}
        DeltaTable(str(tmp_path / "t")).restore(version)

    restore.folder, restore.topic = tmp_path, kafka
    return restore


def stop_after_the_first_commit(folder, topic, partition=0, **options):
    """Applies one message of ``partition``: the others arrive, for this run, after it has stopped."""
    applied = table_sink(folder).applied_offset(partition)
    hidden = {p: list(records) for p, records in topic.records.items()}
    for p, records in topic.records.items():
        done = applied if p == partition else table_sink(folder).applied_offset(p)
        del records[(-1 if done is None else done) + 1 + (p == partition) :]
    before = DeltaTable(str(folder / "t")).version()
    run_once(folder, **{**ONE, **options})
    topic.records.update(hidden)
    return DeltaTable(str(folder / "t")).version() - before


@pytest.mark.parametrize("first", [0, 1])
@pytest.mark.parametrize("version", [BOTH_OLD, ONLY_ONE])
@pytest.mark.parametrize("group", ["earliest", "latest", "latest, and Kafka forgot the group"])
def test_a_stop_after_the_first_commit_loses_nothing(restored, first, version, group):
    """`ONLY_ONE`: the restored version does not know partition 1, which is then read from its start."""
    tmp_path, kafka = restored.folder, restored.topic
    auto_offset_reset, _, forgotten = group.partition(", ")
    options = {"kafka": {"auto_offset_reset": auto_offset_reset}}
    restored(version)
    if forgotten:
        kafka.group.clear()
    assert stop_after_the_first_commit(tmp_path, kafka, first, **options) == 1
    if forgotten:
        kafka.group.clear()
    run_once(tmp_path, **ONE, **options)
    assert live_names(tmp_path) == {1: "new", 2: "new"}


def test_what_the_restored_version_does_not_know_survives_a_checkpoint(tmp_path, kafka, restored):
    restored(ONLY_ONE)
    assert stop_after_the_first_commit(tmp_path, kafka) == 1
    table_sink(tmp_path).maintain("compact", 1, ["id"], None)
    assert table_sink(tmp_path).applied_offset(1) == -1
    run_once(tmp_path, **ONE)
    assert live_names(tmp_path) == {1: "new", 2: "new"}


def test_a_conflict_on_the_first_commit_loses_nothing(tmp_path, kafka, restored, monkeypatch, caplog):
    restored(BOTH_OLD)
    merge = DeltaSink._merge

    def after_a_compaction(sink, *args):
        monkeypatch.setattr(DeltaSink, "_merge", merge)
        DeltaTable(sink.uri).optimize.compact()
        return merge(sink, *args)

    monkeypatch.setattr(DeltaSink, "_merge", after_a_compaction)
    assert stop_after_the_first_commit(tmp_path, kafka) == 2
    assert "commit conflict" in caplog.text
    run_once(tmp_path, **ONE)
    assert live_names(tmp_path) == {1: "new", 2: "new"}


def test_a_first_batch_of_tombstones_loses_nothing(tmp_path, kafka):
    run_once(tmp_path, **ONE)
    kafka.add("tombstone", 9, partition=0)
    for key, partition in ((1, 0), (2, 1)):
        kafka.add("u", key, pos=key + 2, name="new", partition=partition)
    run_once(tmp_path, **ONE)
    DeltaTable(str(tmp_path / "t")).restore(BOTH_OLD)
    assert stop_after_the_first_commit(tmp_path, kafka) == 0  # nothing to merge: no commit
    assert stop_after_the_first_commit(tmp_path, kafka, 1) == 1
    run_once(tmp_path, **ONE)
    assert live_names(tmp_path) == {1: "new", 2: "new"}


@pytest.mark.parametrize("version", [BOTH_OLD, ONLY_ONE])
def test_the_first_commit_has_the_positions_of_the_restored_rows(tmp_path, kafka, restored, version):
    restored(version)
    wanted = table_sink(tmp_path).last_positions()
    assert set(wanted) == set(range(version))
    assert stop_after_the_first_commit(tmp_path, kafka) == 1
    after = table_sink(tmp_path).last_positions()
    assert after.pop(0) > wanted.pop(0)
    assert after == wanted


def test_a_restore_under_a_running_applier_stops_it(tmp_path, kafka, restored, monkeypatch):
    """It has read past the messages that the restored rows need: only a new start reads them again."""
    restored(BOTH_OLD)
    run_once(tmp_path, **ONE)
    kafka.add("u", 2, pos=9, name="newest", partition=1)
    merge = DeltaSink._merge

    def after_a_restore(sink, *args):
        monkeypatch.setattr(DeltaSink, "_merge", merge)
        DeltaTable(sink.uri).restore(BOTH_OLD)
        return merge(sink, *args)

    monkeypatch.setattr(DeltaSink, "_merge", after_a_restore)
    with pytest.raises(RestoredTableError, match="while the applier"):
        run_once(tmp_path, **ONE)
    run_once(tmp_path, **ONE)
    assert live_names(tmp_path) == {1: "new", 2: "newest"}


@pytest.mark.parametrize("left_out", ["tombstone", "t"])
def test_latest_keeps_the_history_out_that_the_job_skipped(tmp_path, kafka, left_out):
    """Partition 1 got only messages without a row, so the table has no offset of it."""
    options = {**ONE, "kafka": {"auto_offset_reset": "latest"}}
    kafka.group = {0: 0}  # partition 1 starts at its end
    run_once(tmp_path, **options)
    assert live_names(tmp_path) == {1: "old"}
    kafka.group = {0: 1, 1: 1}
    kafka.add(left_out, 9, partition=1)
    assert run_once(tmp_path, **options)["commits"] == 0
    kafka.add("c", 3, pos=9, name="three", partition=1)
    run_once(tmp_path, **options)
    assert live_names(tmp_path) == {1: "old", 3: "three"}
