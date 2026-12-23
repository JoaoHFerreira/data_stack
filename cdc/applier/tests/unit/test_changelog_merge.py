"""The small files of the change log become one per closed day, and no event is lost on the way."""

import datetime as dt
import json

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest
from fake_kafka import FakeKafka, run_once

from cdc_applier import changelog_merge, runner
from cdc_applier.changelog import SCHEMA, ChangeLogWriter
from cdc_applier.changelog_merge import ChangeLogMergeError, ChangeLogMerger
from cdc_applier.config import S3Config, load_job

from conftest import Factory

YESTERDAY = dt.datetime(2026, 12, 21, 23, 59, tzinfo=dt.UTC)
TODAY = dt.date(2026, 12, 22)
LARGE = 128 * 1024 * 1024


class Log:
    """A change log on disk, written by the applier's own writer."""

    def __init__(self, folder):
        self.path = folder / "log"
        self.factory = Factory()

    def write(self, batches, start=YESTERDAY, rows=2):
        writer = ChangeLogWriter(str(self.path), S3Config())
        for number in range(batches):
            records = [self.factory.record("c", n, {"name": f"n{n}"}, pos=n + 1) for n in range(rows)]
            records.append(self.factory.record("tombstone", number))
            writer.write(self.factory.events(records), start - dt.timedelta(seconds=number))

    def files(self, kind="*"):
        return sorted(self.path.glob(f"_ingest_date=*/part-{kind}-*.parquet"))

    def rows(self):
        """Every row with every column, in the order of the messages."""
        table = pa.concat_tables(pq.ParquetFile(file).read() for file in self.files())
        assert table.schema == SCHEMA
        return sorted(table.to_pylist(), key=lambda row: (row["_offset"], row["_ingested_at"]))

    def merge(self, target=LARGE, today=TODAY):
        return ChangeLogMerger(str(self.path), S3Config(), target).run(today)


@pytest.fixture
def change_log(tmp_path):
    return Log(tmp_path)


def test_a_closed_day_becomes_one_file_with_every_row(change_log):
    change_log.write(20)
    before = change_log.rows()
    assert {row["op"] for row in before} == {"c", "tombstone"}
    result = change_log.merge()
    assert result == {"days": ["2026-12-21"], "files_added": 1, "files_removed": 20, "rows": 60}
    (merged,) = change_log.files()
    assert merged.name.startswith("part-merged-") and merged.parent.name == "_ingest_date=2026-12-21"
    assert change_log.rows() == before


def test_the_folder_of_today_is_left_alone(change_log):
    change_log.write(3, start=dt.datetime(2026, 12, 22, 0, 0, 10, tzinfo=dt.UTC))
    before = change_log.files()
    assert change_log.merge()["days"] == [] and change_log.files() == before


def test_a_second_run_changes_nothing(change_log):
    change_log.write(3)
    change_log.merge()
    before = change_log.files()
    assert change_log.merge() == {"days": [], "files_added": 0, "files_removed": 0, "rows": 0}
    assert change_log.files() == before


def test_a_file_that_comes_late_is_merged_by_the_next_run(change_log):
    """A batch that started before midnight, written after the merge."""
    change_log.write(3)
    change_log.merge()
    change_log.write(1, start=YESTERDAY + dt.timedelta(seconds=30))
    before = change_log.rows()
    assert change_log.merge()["files_removed"] == 1
    assert change_log.rows() == before and not change_log.files("00000")
    settled = change_log.files()
    assert change_log.merge()["days"] == [] and change_log.files() == settled


def test_an_event_that_was_logged_twice_stays_twice(change_log):
    """A batch replayed after a crash has another `_ingested_at`, and the lineage tool names that time."""
    change_log.write(2)
    change_log.factory.offset = 0
    change_log.write(2, start=YESTERDAY - dt.timedelta(minutes=5))
    before = change_log.rows()
    assert len(before) == 12
    change_log.merge()
    assert change_log.rows() == before


def test_a_run_that_stopped_before_deleting_is_finished_by_the_next(change_log, monkeypatch):
    change_log.write(6)
    before = change_log.rows()
    monkeypatch.setattr(changelog_merge, "file_remover", lambda path, s3: fail_after(path, 2))
    with pytest.raises(OSError, match="stopped"):
        change_log.merge()
    monkeypatch.undo()
    assert len(change_log.files("merged")) == 1 and 0 < len(change_log.files("00000")) < 6
    change_log.write(1, start=YESTERDAY + dt.timedelta(seconds=9))  # and one more came since
    after = [row for row in change_log.rows() if row["_offset"] >= 18]

    change_log.merge()

    assert change_log.rows() == before + after  # once each: nothing is missing, nothing merged twice
    assert not change_log.files("00000")


def fail_after(path, deletions):
    left = [deletions]
    remove = original_remover(path, S3Config())

    def limited(relative):
        left[0] -= 1
        if left[0] < 0:
            raise OSError("stopped")
        remove(relative)

    return limited


original_remover = changelog_merge.file_remover


def test_nothing_is_deleted_when_the_merged_file_lacks_a_row(change_log, monkeypatch):
    change_log.write(4)
    before = change_log.files()
    store = ChangeLogMerger._store

    def lose_a_row(self, path, content):
        table = pq.ParquetFile(pa.BufferReader(content)).read()
        shorter = pa.BufferOutputStream()
        pq.write_table(table.slice(0, table.num_rows - 1), shorter)
        store(self, path, shorter.getvalue())

    monkeypatch.setattr(ChangeLogMerger, "_store", lose_a_row)
    with pytest.raises(ChangeLogMergeError, match="holds the rows of 3 of its 4 small files"):
        change_log.merge()
    assert set(before) <= set(change_log.files())


@pytest.mark.parametrize("column", SCHEMA.names)
def test_nothing_is_deleted_when_a_value_of_any_column_differs(change_log, monkeypatch, column):
    change_log.write(3)
    before = change_log.files()
    store = ChangeLogMerger._store

    def lose_a_value(self, path, content):
        table = pq.ParquetFile(pa.BufferReader(content)).read()
        first = table[column].slice(0, 1).to_pylist()[0]
        kind = table.schema.field(column).type
        changed = pa.array([other_value(first, kind)], kind)
        values = pa.chunked_array([changed, *table[column].slice(1).chunks])
        table = table.set_column(table.schema.get_field_index(column), column, values)
        out = pa.BufferOutputStream()
        pq.write_table(table, out)
        store(self, path, out.getvalue())

    monkeypatch.setattr(ChangeLogMerger, "_store", lose_a_value)
    with pytest.raises(ChangeLogMergeError):
        change_log.merge()
    assert set(before) <= set(change_log.files())


def other_value(value, kind):
    if value is None:
        return "x" if pa.types.is_string(kind) else 1
    if isinstance(value, dt.datetime):
        return value + dt.timedelta(microseconds=1)
    return value + (1 if isinstance(value, int) else "x")


def test_a_reader_never_misses_an_event_while_a_day_is_merged(change_log, monkeypatch):
    """A listing at every step of the merge has every event, and the merged file sorts after the small ones:
    S3 lists by name, so a listing that goes on during the merge cannot miss both."""
    change_log.write(5)
    before = {row["_offset"] for row in change_log.rows()}
    seen = []

    def look(path, s3):
        remove = original_remover(path, s3)

        def look_and_remove(relative):
            seen.append({row["_offset"] for row in change_log.rows()})
            remove(relative)

        return look_and_remove

    monkeypatch.setattr(changelog_merge, "file_remover", look)
    monkeypatch.setattr(changelog_merge, "PARALLEL_FILES", 1)
    change_log.merge()
    assert seen == [before] * 5
    small, merged = "part-00000-ffffffff", change_log.files("merged")[0].name
    assert small < merged


def test_a_merged_file_appears_when_it_is_complete(change_log, monkeypatch):
    change_log.write(3)
    before = change_log.rows()

    monkeypatch.setattr(changelog_merge, "arrow_filesystem", lambda path, s3: (NoRename(), path))
    with pytest.raises(OSError, match="killed"):
        change_log.merge()
    monkeypatch.undo()
    readable = sorted(change_log.path.rglob("*.parquet"))
    assert readable == change_log.files("00000") and len(readable) == 3
    change_log.merge()
    assert change_log.rows() == before


class NoRename(pafs.LocalFileSystem):
    def move(self, src, dest):
        raise OSError("killed")


def test_two_runs_at_the_same_time_lose_nothing(change_log, monkeypatch):
    """The second one merges everything while the first is between writing its file and deleting."""
    change_log.write(4)
    before = change_log.rows()
    held = ChangeLogMerger._delete_merged

    def meet(self, path, files):
        monkeypatch.setattr(ChangeLogMerger, "_delete_merged", held)
        change_log.merge()
        held(self, path, files)

    monkeypatch.setattr(ChangeLogMerger, "_delete_merged", meet)
    with pytest.raises(FileNotFoundError):
        change_log.merge()
    assert change_log.rows() == before


def test_a_large_day_is_never_in_memory_at_once(change_log, monkeypatch):
    """It is read, written and compared in row groups, and split over files of about the target size."""
    monkeypatch.setattr(changelog_merge, "ROW_GROUP_BYTES", 40_000)
    change_log.write(30, rows=10)
    before = change_log.rows()
    whole = change_log.merge(target=1)
    assert change_log.rows() == before
    assert whole["files_added"] > 3 and whole["files_removed"] == 30
    groups = [pq.ParquetFile(file).metadata.row_group(0) for file in change_log.files()]
    assert max(group.num_rows for group in groups) < len(before) / 3


def test_files_with_other_columns_get_a_merged_file_of_their_own(change_log):
    change_log.write(3)
    folder = change_log.path / "_ingest_date=2026-12-21"
    written = pq.ParquetFile(change_log.files()[0]).read()
    for number in range(2):
        table = written.set_column(
            written.schema.get_field_index("_ingested_at"),
            "_ingested_at",
            pa.array(
                [YESTERDAY + dt.timedelta(seconds=number + 1)] * written.num_rows, SCHEMA.field(-1).type
            ),
        )
        table = table.append_column("later", pa.array(["kept"] * written.num_rows))
        pq.write_table(table, folder / f"part-00000-{number:08}-0000-0000-0000-000000000000.parquet")
    assert change_log.merge()["files_removed"] == 5
    schemas = [pq.read_schema(file) for file in change_log.files()]
    assert sorted(len(schema.names) for schema in schemas) == [len(SCHEMA.names), len(SCHEMA.names) + 1]


def test_files_that_the_applier_did_not_write_are_left_alone(change_log):
    change_log.write(3)
    folder = change_log.path / "_ingest_date=2026-12-21"
    (folder / "notes.txt").write_text("mine")
    pq.write_table(pa.table({"a": [1]}), folder / "other.parquet")
    (change_log.path / "backup").mkdir()
    pq.write_table(pa.table({"a": [1]}), change_log.path / "backup/part-00000-x.parquet")
    change_log.merge()
    assert (folder / "notes.txt").exists() and (folder / "other.parquet").exists()
    assert (change_log.path / "backup/part-00000-x.parquet").exists()


def test_a_log_that_does_not_exist_yet(change_log):
    assert change_log.merge()["days"] == []


def maintain(folder, **log):
    """`cdc-applier --maintenance` for the table of `run_once` and one that keeps no log."""
    tables = [{"name": "t", "topic": "cdc.t", "target": {"path": str(folder / "t")}, **log}]
    tables.append({"name": "u", "topic": "cdc.u", "target": {"path": str(folder / "u")}})
    kafka = {"bootstrap_servers": "unused:9092", "group_id": "g"}
    job = {"version": 1, "source": {"connector": "postgres"}, "kafka": kafka, "tables": tables}
    return runner.run_maintenance(load_job(text=json.dumps(job)))["tables"]


def test_maintenance_merges_the_log_and_says_so(tmp_path, monkeypatch):
    kafka, clock = FakeKafka(), [YESTERDAY + dt.timedelta(seconds=n) for n in range(4)]
    for key in range(4):
        kafka.add("c", key, pos=key + 1, name="x")
    options = {"changelog": {"path": str(tmp_path / "log")}}
    monkeypatch.setattr(runner, "Consumer", kafka)
    monkeypatch.setattr(runner, "utcnow", lambda: clock.pop(0))
    run_once(tmp_path, table=options, apply={"max_batch_messages": 1})
    log = Log(tmp_path)
    before = log.rows()

    monkeypatch.setattr(runner, "utcnow", lambda: YESTERDAY)
    assert maintain(tmp_path, **options)["t"]["changelog"]["days"] == []
    monkeypatch.setattr(runner, "utcnow", lambda: YESTERDAY + dt.timedelta(days=1))
    tables = maintain(tmp_path, **options)

    merged = {"days": ["2026-12-21"], "files_added": 1, "files_removed": 4, "rows": 4}
    assert tables["t"]["changelog"] == merged and "version" in tables["t"]
    assert "changelog" not in tables["u"]
    assert log.rows() == before
