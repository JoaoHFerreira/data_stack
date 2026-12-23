"""Rows of CDC tables. The applier writes every table and change log here; no log is written by hand.

Each event carries its own place (``made_by``), so the table itself says which event made a row.
"""

from __future__ import annotations

import base64
import json
import os
import random
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from stack_lineage.cli import main
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.lake import LakeDataset
from stack_lineage.live_rows import LiveOutcome, LiveStory
from stack_lineage.live_table import LiveTable
from stack_lineage.model import Dataset

from .conftest import Stack, engine_command, engine_environment, silver_command
from .live_lake import APPLIER, KAFKA_VALUES, ORDERS, Json, LiveLake, Topic

UNCHANGED = "__debezium_unavailable_value"
MYSQL = "cdc.operations.operations_mysql.operations.inventory"
FIRST_FILE_S = 1_700_000_000
COMMITS_AFTER_A_CHECKPOINT = 55  # delta.checkpointInterval is 50


@pytest.fixture
def lake(tmp_path: Path) -> LiveLake:
    return LiveLake(tmp_path)


@pytest.fixture
def without_log(tmp_path: Path) -> LiveLake:
    return LiveLake(tmp_path, logs=False)


def place(story: LiveStory) -> tuple[int, int] | None:
    return None if story.event is None else (story.event.partition, story.event.offset)


class RandomChanges:
    """Changes of a few keys in two partitions, some of them sent again as after a restart of Debezium."""

    def __init__(self, seed: int):
        self._chance = random.Random(seed)  # noqa: S311
        self._topic = Topic()
        self.last_place: dict[int, int] = {}  # key -> where its last change is in the source's log
        self.alive: set[int] = set()

    def batch(self) -> list[Json]:
        return [self._change(self._chance.randint(1, 15)) for _ in range(self._chance.randint(1, 12))]

    def _change(self, key: int) -> Json:
        partition = key % 2
        offset = self._topic.offsets.get(partition, 0)
        row = {"id": key, "made_by": f"{partition}@{offset}"}
        if key in self.alive and self._chance.random() < 0.2:
            return self._topic.event("u", row, partition=partition, lsn=self.last_place[key])
        op = self._chance.choice("uud") if key in self.alive else "c"
        self.alive.add(key)
        if op == "d":
            self.alive.remove(key)
        event = self._topic.event(op, row, partition=partition)
        self.last_place[key] = self._topic.lsn
        return event


def test_the_tool_names_the_event_that_the_table_itself_names(lake: LiveLake) -> None:
    changes = RandomChanges(seed=26)
    lake.apply(*[changes.batch() for _ in range(12)])
    stored = {row["id"]: row["made_by"] for row in lake.stored_rows()}
    assert set(stored) == changes.alive and len(stored) > 5
    stories = {key: lake.story(id=key) for key in changes.last_place}
    gone = {key for key, story in stories.items() if story.outcome is LiveOutcome.DELETED}
    assert gone == set(stories) - set(stored) and gone
    found = {key: place(stories[key]) for key in stored}
    assert found == {key: tuple(map(int, made_by.split("@"))) for key, made_by in stored.items()}
    assert {stories[key].event.op for key in gone} == {"d"}  # type: ignore[union-attr]


def test_a_row_with_a_change_log(lake: LiveLake) -> None:
    topic = Topic()
    lake.apply([topic.event("c", {"id": 1, "n": "a"}), topic.event("c", {"id": 2, "n": "b"})])
    lake.apply([topic.event("u", {"id": 1, "n": "c"})])
    story = lake.story(id=1)
    assert (story.outcome, story.reasons, place(story)) == (LiveOutcome.KEPT, (), (0, 2))
    assert [change.op for change in story.changes] == ["c", "u"]
    assert (str(story.source.dataset), story.source.key) == (
        "postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders",
        (("id", 1),),
    )


def test_without_a_change_log_the_offset_is_unknown(without_log: LiveLake) -> None:
    without_log.apply([Topic().event("c", {"id": 1, "n": "a"})])
    story = without_log.story(id=1)
    assert (story.outcome, story.event) == (LiveOutcome.KEPT, None)
    assert story.event_unknown == "the table keeps no change log"
    assert story.row is not None and (story.row.op, story.row.position) == ("c", f"{10:020d}.001700000000010")


def test_a_deleted_row_is_explained_by_an_older_version_of_the_table(without_log: LiveLake) -> None:
    topic = Topic()
    without_log.apply(
        [topic.event("c", {"id": key, "n": "a"}) for key in (1, 2)],
        [topic.event("u", {"id": 1, "n": "b"})],
        [topic.event("d", {"id": 1, "n": ""}), topic.tombstone({"id": 1})],
        [topic.event("u", {"id": 2, "n": "b"})],
    )
    story = without_log.story(id=1)
    assert story.outcome is LiveOutcome.DELETED and "changed key" in story.reasons[0]
    assert story.look_back is not None and story.look_back.removal is not None
    removal = story.look_back.removal
    assert (removal.commit.version, removal.is_by_applier, removal.row.op) == (3, True, "u")
    assert story.event_unknown == "the table keeps no change log"


def test_a_row_that_never_was_is_not_called_deleted(lake: LiveLake) -> None:
    lake.apply([Topic().event("c", {"id": 1, "n": "a"})])
    for table in (lake, lake.with_(logs=False)):
        story = table.story(id=9)
        assert story.outcome is LiveOutcome.UNKNOWN
        assert story.look_back is not None and (story.look_back.since, story.look_back.stop) == (0, "")
    with pytest.raises(LineageError, match="'x' is not a value of id"):
        lake.ask(id="x")
    with pytest.raises(LineageError, match="there is no column ID: id, n, _source"):
        lake.ask(ID=1)


def test_history_that_is_gone_makes_the_answer_unknown(without_log: LiveLake) -> None:
    topic = Topic()
    without_log.apply(
        [topic.event("c", {"id": key, "n": "a"}) for key in (1, 2)], [topic.event("d", {"id": 1})]
    )
    assert without_log.story(id=1).outcome is LiveOutcome.DELETED
    without_log.apply([topic.event("u", {"id": 2, "n": "b"})], vacuum_hours=0)
    story = without_log.story(id=1)
    assert (story.outcome, story.event) == (LiveOutcome.UNKNOWN, None)
    assert story.look_back is not None and "are deleted" in story.look_back.stop


def test_the_look_back_stops_at_its_limit_and_says_so(without_log: LiveLake) -> None:
    topic = Topic()
    without_log.apply(
        [topic.event("c", {"id": key, "n": "a"}) for key in (1, 2)],
        [topic.event("d", {"id": 1})],
        *([topic.event("u", {"id": 2, "n": str(n)})] for n in range(4)),
    )
    assert without_log.story(id=1).outcome is LiveOutcome.DELETED
    story = without_log.story(id=1, look_back=2)
    assert story.outcome is LiveOutcome.UNKNOWN
    assert story.look_back is not None and story.look_back.stop == "older ones were not read (--look-back)"


def test_a_soft_deleted_row_is_there_and_marked(lake: LiveLake) -> None:
    soft = lake.with_(table_keys={"delete_mode": "soft"})
    topic = Topic()
    soft.apply([topic.event("c", {"id": 1, "n": "a"})], [topic.event("d", {"id": 1, "n": ""})])
    story = soft.story(id=1)
    assert (story.outcome, place(story)) == (LiveOutcome.MARKED, (0, 1))
    soft.apply([topic.event("c", {"id": 1, "n": "b"})])
    revived = soft.story(id=1)
    assert (revived.outcome, place(revived)) == (LiveOutcome.KEPT, (0, 2))


def test_a_changed_key_is_followed_to_the_other_key(lake: LiveLake) -> None:
    """Debezium sends it as a delete and an insert with one place in the source's log."""
    topic = Topic()
    lake.apply([topic.event("c", {"id": 1, "n": "a"}), topic.event("c", {"id": 5, "n": "x"})])
    delete = topic.event("d", {"id": 1, "n": ""})
    lake.apply([delete, topic.tombstone({"id": 1}), topic.event("c", {"id": 9, "n": "a"}, lsn=topic.lsn)])
    lake.apply([topic.event("u", {"id": 9, "n": "b"}), topic.event("d", {"id": 5, "n": ""})])
    old, new, only_deleted = (lake.story(id=key) for key in (1, 9, 5))
    assert old.outcome is LiveOutcome.DELETED and new.outcome is LiveOutcome.KEPT
    assert old.key_change is not None and (old.key_change.half.op, old.key_change.other) == (
        "d",
        (("id", 9),),
    )
    assert new.key_change is not None and (new.key_change.half.op, new.key_change.other) == (
        "c",
        (("id", 1),),
    )
    assert only_deleted.outcome is LiveOutcome.DELETED and only_deleted.key_change is None
    lake.apply([topic.event("c", {"id": 5, "n": "y"}, lsn=topic.lsn)])
    same_key = lake.story(id=5)
    assert same_key.outcome is LiveOutcome.KEPT and same_key.key_change is None


def test_a_change_that_was_logged_and_not_applied(lake: LiveLake) -> None:
    """The applier writes the change log first. Here the merge fails: the type of a column changed."""
    topic = Topic()
    lake.apply([topic.event("c", {"id": 1, "n": 5})])
    lake.apply([topic.event("u", {"id": 1, "n": "a"}), topic.event("c", {"id": 2, "n": "a"})], fails=True)
    behind, waiting = lake.story(id=1), lake.story(id=2)
    assert (behind.outcome, place(behind)) == (LiveOutcome.BEHIND, (0, 0))
    assert behind.reasons == (
        "partition 0, offset 1 is not applied yet: the table has the changes up to offset 0",
    )
    assert (waiting.outcome, place(waiting)) == (LiveOutcome.NOT_APPLIED, (0, 2))


def test_snapshot_rows_keep_their_uncertain_place(lake: LiveLake) -> None:
    """An incremental snapshot row has no place of its own; the applier derives one, or gives none."""
    topic = Topic()
    lake.apply([topic.event("r", {"id": 7, "n": "first"}, incremental=True)])
    lake.apply([topic.event("r", {"id": 1, "n": "a"}), topic.event("c", {"id": 2, "n": "b"})])
    lake.apply([topic.event("r", {"id": key, "n": "s"}, incremental=True) for key in (2, 3)])
    no_place, initial, derived = (lake.story(id=key) for key in (7, 1, 3))
    assert no_place.row is not None and (no_place.row.position, place(no_place)) == (None, (0, 0))
    assert initial.row is not None and (initial.row.op, place(initial)) == ("r", (0, 1))
    assert derived.row is not None and derived.row.position is not None
    assert derived.row.position.endswith("~") and place(derived) == (0, 4)
    assert all(story.outcome is LiveOutcome.KEPT for story in (no_place, initial, derived))
    assert no_place.key_change is initial.key_change is derived.key_change is None


def test_compaction_moves_a_row_and_keeps_its_answer(lake: LiveLake) -> None:
    topic = Topic()
    lake.apply(*([topic.event("c", {"id": key, "n": "a"})] for key in range(5)))
    lake.apply([topic.event("d", {"id": 3, "n": ""})])
    assert '"OPTIMIZE"' in "".join(path.read_text() for path in (lake.table / "_delta_log").glob("*.json"))
    story = lake.story(id=2)
    assert (story.outcome, place(story)) == (LiveOutcome.KEPT, (0, 2))
    lost = lake.with_(logs=False).story(id=3)
    assert lost.outcome is LiveOutcome.DELETED


def test_two_sources_that_share_a_key(tmp_path: Path) -> None:
    """Two regions in one table: one row per key, whichever was applied last by the position."""
    south = LiveLake(tmp_path, topic="cdc.sales.south_pg.sales.orders")
    north = south.with_(topic=ORDERS)
    south.apply([Topic(south.topic).event("c", {"id": key, "n": "south"}) for key in (1, 2)])
    north.apply([Topic(lsn=100).event("c", {"id": 1, "n": "north"})])
    answer = north.ask(south, id=1)
    assert "more than one topic writes this table" in answer.notes[0]
    (story,) = answer.stories
    assert (story.topic, story.outcome) == (ORDERS, LiveOutcome.KEPT)
    assert north.story(south, id=2).topic == south.topic
    stranger = north.story(id=2)
    assert stranger.outcome is LiveOutcome.UNKNOWN
    assert "south_pg/commerce/sales.orders, which is not a topic" in stranger.reasons[0]


@pytest.mark.parametrize("logs", [True, False])
def test_a_row_that_something_else_removed(lake: LiveLake, logs: bool) -> None:
    lake.apply([Topic().event("c", {"id": key, "n": "a"}) for key in (1, 2)])
    lake.delta("table.delete('id = 1')")
    story = lake.with_(logs=logs).story(id=1)
    assert story.outcome is LiveOutcome.REMOVED
    assert story.look_back is not None and story.look_back.removal is not None
    assert story.look_back.removal.commit.operation == "DELETE"


def test_one_change_that_was_sent_three_times(lake: LiveLake) -> None:
    """Of two in one batch the applier takes the last; one more in a later batch changes nothing."""
    topic = Topic()
    lake.apply(
        [topic.event("c", {"id": 1, "made_by": "0"})],
        [topic.event("u", {"id": 1, "made_by": str(n)}, lsn=50) for n in (1, 2)],
        [topic.event("u", {"id": 1, "made_by": "3"}, lsn=50)],
    )
    assert [row["made_by"] for row in lake.stored_rows()] == ["2"]
    story = lake.story(id=1)
    assert (story.outcome, place(story), len(story.changes)) == (LiveOutcome.KEPT, (0, 2), 4)


def test_a_source_whose_log_started_again(lake: LiveLake) -> None:
    """cdc/README.md, "Failure scenarios": the applier leaves out changes with positions that went back."""
    topic = Topic()
    lake.apply([topic.event("c", {"id": key, "n": "a"}, lsn=1000 + key) for key in (1, 2)])
    lake.apply([topic.event("u", {"id": 1, "n": "b"}, lsn=5), topic.event("d", {"id": 2}, lsn=6)])
    assert [row["n"] for row in lake.stored_rows()] == ["a", "a"]
    for key, offset in ((1, 2), (2, 3)):
        story = lake.story(id=key)
        assert (story.outcome, place(story)) == (LiveOutcome.BEHIND, (0, key - 1))
        assert f"partition 0, offset {offset} came later with an older position" in story.reasons[0]


def test_the_last_delete_is_not_certain_after_such_a_start(lake: LiveLake) -> None:
    topic = Topic()
    for lsns in ((1000, 1010), (5, 7)):
        lake.apply(*([topic.event(op, {"id": 1}, lsn=lsn)] for op, lsn in zip("cd", lsns, strict=True)))
    story = lake.story(id=1)
    assert (lake.stored_rows(), story.outcome) == ([], LiveOutcome.DELETED)
    assert story.reasons[0].endswith("the last change may be another one")


def test_changes_that_a_restarted_connector_sends_again(lake: LiveLake) -> None:
    """They come later with older positions, and are no sign of a source whose log started again."""
    topic = Topic()
    changes = [("c", 10), ("u", 20), ("c", 10), ("u", 20)]
    lake.apply(*([topic.event(op, {"id": 1, "n": "a"}, lsn=lsn)] for op, lsn in changes))
    story = lake.story(id=1)
    assert (story.outcome, story.reasons, place(story)) == (LiveOutcome.KEPT, (), (0, 1))


def test_an_old_change_that_was_sent_again_after_the_delete(lake: LiveLake) -> None:
    """cdc/README.md, "Failure scenarios": the row comes back until the delete is sent again."""
    topic = Topic()
    lake.apply([topic.event("c", {"id": 1, "n": "a"})], [topic.event("d", {"id": 1, "n": ""})])
    lake.apply([topic.event("c", {"id": 1, "n": "a"}, lsn=10)])
    story = lake.story(id=1)
    assert (story.outcome, place(story)) == (LiveOutcome.BEHIND, (0, 2))
    assert "the table is past partition 0, offset 1 (it is at 2) and does not show it" in story.reasons[0]


def test_a_partition_column_outside_the_key(lake: LiveLake) -> None:
    """An older applier also matched by it: it found no row to update or to delete, and the old one stayed."""
    split = lake.with_(table_keys={"target": {"partition_by": ["city"]}})
    topic = Topic()
    older = split.with_(table_keys={**split.table_keys, "primary_key": ["id", "city"]})
    older.apply(
        [topic.event("c", {"id": 1, "city": "São Paulo/BR"}), topic.event("c", {"id": 2, "city": "x"})]
    )
    older.apply([topic.event("u", {"id": 1, "city": "Rio"})], [topic.event("d", {"id": 2, "city": ""})])
    assert len(split.stored_rows()) == 3
    stories = {story.key: story for story in split.ask(id=1).stories}
    old = stories[(("id", 1), ("city", "São Paulo/BR"))]
    new = stories[(("id", 1), ("city", "Rio"))]
    assert (new.outcome, new.reasons, place(new)) == (LiveOutcome.KEPT, (), (0, 2))
    assert old.outcome is LiveOutcome.BEHIND and "another row differs only in city" in old.reasons[1]
    assert split.story(id=2).outcome is LiveOutcome.BEHIND
    (without,) = split.with_(logs=False).ask(id=1, city="São Paulo/BR").stories
    assert without.outcome is LiveOutcome.KEPT


def test_a_change_log_that_does_not_go_back_far_enough(lake: LiveLake) -> None:
    topic = Topic()
    first = [topic.event("c", {"id": key, "n": "a"}) for key in (1, 2)]
    lake.with_(logs=False).apply(first)
    lake.apply([topic.event("u", {"id": 2, "n": "b"})])
    story = lake.story(id=1)
    assert (story.outcome, story.event) == (LiveOutcome.KEPT, None)
    assert story.event_unknown is not None and "it starts later" in story.event_unknown
    # Read again for the log only, as `--reset-offsets earliest` does; the table does not change.
    other = lake.with_(folder=lake.folder / "again")
    other.folder.mkdir()
    other.apply(first)
    shutil.copytree(other.change_log, lake.change_log, dirs_exist_ok=True)
    read_again = lake.story(id=1)
    assert read_again.event is None and read_again.event_unknown is not None
    assert read_again.event_unknown.endswith("only as read at another time: partition 0, offset 0")


def test_two_snapshots_with_one_derived_position(lake: LiveLake) -> None:
    """Both rows get the place of the last change before them, so an equal position proves nothing."""
    topic = Topic()
    read = [topic.event("c", {"id": 2, "n": "a"}), topic.event("r", {"id": 1, "n": "a"}, incremental=True)]
    lake.with_(logs=False).apply(read)
    lake.apply([topic.event("r", {"id": 1, "n": "b"}, incremental=True)])
    assert {row["n"] for row in lake.stored_rows()} == {"a"}
    story = lake.story(id=1)
    assert (story.outcome, story.event, len(story.changes)) == (LiveOutcome.KEPT, None, 1)
    assert story.event_unknown is not None and "it starts later" in story.event_unknown


def test_a_value_outside_the_key_does_not_prove_a_delete(without_log: LiveLake) -> None:
    topic = Topic()
    without_log.apply(
        [topic.event("c", {"id": 1, "mail": "old"})], [topic.event("u", {"id": 1, "mail": "new"})]
    )
    assert without_log.story(mail="new").outcome is LiveOutcome.KEPT
    story = without_log.story(mail="old")
    assert story.outcome is LiveOutcome.UNKNOWN
    assert "the applier finds a row by id, not by mail: that value may have changed" in story.reasons[0]
    logged = without_log.with_(logs=True)
    logged.apply([topic.event("c", {"id": 2, "mail": "other"})])
    answer = logged.ask(mail="old")
    assert answer.stories[0].outcome is LiveOutcome.UNKNOWN
    assert "a row with this value that is gone would not show" in logged.ask(mail="other").notes[0]
    assert "mail is not part of the key of its messages (id)" in answer.notes[0]


def test_key_columns_that_need_quotes(without_log: LiveLake) -> None:
    topic = Topic(key=("OrderId", 'a "b" = c', "é"))
    row = {"OrderId": 1, 'a "b" = c': "x", "é": 2}
    without_log.apply([topic.event("c", row)], [topic.event("d", row)])
    assert without_log.story(**row).outcome is LiveOutcome.DELETED


def test_a_part_of_the_key(lake: LiveLake) -> None:
    topic = Topic(key=("order", "line"))
    lines = [{"order": 1, "line": line} for line in (1, 2, 3)]
    lake.apply([topic.event("c", row) for row in lines], [topic.event("d", lines[1])])
    logged = lake.ask(order=1)
    assert logged.notes == []
    outcomes = {story.key: story.outcome for story in logged.stories}
    assert [outcomes[tuple(row.items())] for row in lines] == [
        LiveOutcome.KEPT,
        LiveOutcome.DELETED,
        LiveOutcome.KEPT,
    ]
    answer = lake.with_(logs=False).ask(order=1)
    assert len(answer.stories) == 2 and "a row with this value that is gone would not show" in answer.notes[0]


DECIMAL = {"type": "bytes", "name": "org.apache.kafka.connect.data.Decimal", "parameters": {"scale": "2"}}


@pytest.mark.parametrize(
    ("sent", "logical", "asked"),
    [
        ('a "b"\\ ç', {}, 'a "b"\\ ç'),
        ("5b0c7a40-0000-4000-8000-000000000001", {"name": "io.debezium.data.Uuid"}, None),
        (base64.b64encode((12345).to_bytes(3, "big")).decode(), DECIMAL, "123.45"),
        (20000, {"name": "io.debezium.time.Date"}, "2024-10-04"),
    ],
)
def test_the_key_of_a_message_is_read_as_the_table_has_it(
    lake: LiveLake, sent: Any, logical: Json, asked: str | None
) -> None:
    topic = Topic(logical={"id": logical})
    lake.apply([topic.event("c", {"id": sent, "n": "a"}), topic.event("c", {"id": sent, "n": "b"})])
    lake.apply([topic.event("d", {"id": sent, "n": ""})])
    story = lake.story(id=asked or sent)
    assert (story.outcome, place(story), len(story.changes)) == (LiveOutcome.DELETED, (0, 2), 3)


def test_a_wide_decimal_key_is_not_rounded_into_another_one(
    lake: LiveLake, capsys: pytest.CaptureFixture[str]
) -> None:
    """These keys are equal in the 28 digits that Python calculates with."""
    logical = {"type": "bytes", "name": DECIMAL["name"], "parameters": {"scale": "0"}}
    logical["parameters"]["connect.decimal.precision"] = "38"
    topic = Topic(logical={"id": logical})
    keys = [10**28 + 1, 10**28 + 2]
    sent = [base64.b64encode(key.to_bytes(13, "big")).decode() for key in keys]
    lake.apply([topic.event("c", {"id": value, "n": "a"}) for value in sent])
    lake.apply([topic.event("d", {"id": sent[0], "n": ""})])
    gone, kept = (lake.story(id=key) for key in keys)
    assert (gone.outcome, place(gone), len(gone.changes)) == (LiveOutcome.DELETED, (0, 2), 2)
    assert (kept.outcome, place(kept), len(kept.changes)) == (LiveOutcome.KEPT, (0, 1), 1)
    arguments = ["--cdc", str(lake.job_file()), "--connectors", str(KAFKA_VALUES), "--json"]
    for key, story in zip(keys, (gone, kept), strict=True):
        assert main(["row", "silver.orders", f"id={key}", *arguments]) == 0
        output = capsys.readouterr()
        (live,) = json.loads(output.out)["answers"]
        (row,) = live["rows"]
        assert (live["kind"], row["outcome"]) == ("live", story.outcome.name.lower())
        exact = [{"column": "id", "type": "decimal", "value": str(key)}]
        assert row["key"] == row["source"]["key"] == exact
        assert (row["event"]["partition"], row["event"]["offset"]) == place(story)
        assert len(row["changeLog"]["changes"]) == len(story.changes)


def test_a_key_that_cannot_be_compared_is_not_called_missing(lake: LiveLake) -> None:
    topic = Topic(logical={"id": {"type": "int64", "name": "io.debezium.time.MicroTimestamp"}})
    lake.apply([topic.event("c", {"id": 1_700_000_000_000_000, "n": "a"})])
    story = lake.story(id="2023-11-14 22:13:20Z")
    assert (story.outcome, story.event) == (LiveOutcome.KEPT, None)
    assert story.event_unknown is not None and "does not read a key column of type" in story.event_unknown


def test_a_key_of_another_type_is_not_called_missing(lake: LiveLake) -> None:
    lake.apply([Topic(logical={"id": {"type": "bytes"}}).event("c", {"id": "aGk=", "n": "a"})])
    story = lake.story(id="hi")
    assert (story.outcome, story.event) == (LiveOutcome.KEPT, None)
    assert story.event_unknown is not None and "id as another type than the table" in story.event_unknown


def test_another_database_than_the_connector_says(lake: LiveLake) -> None:
    lake.apply([Topic(database="copy").event("c", {"id": 1, "n": "a"})])
    story = lake.story(id=1)
    assert (story.outcome, story.source.dataset) == (LiveOutcome.KEPT, None)
    assert "/copy/sales.orders, and the connector says postgres://" in (story.source.unknown or "")


def test_a_job_that_was_changed_to_keep_deleted_rows(without_log: LiveLake) -> None:
    topic = Topic()
    without_log.apply([topic.event("c", {"id": 1, "n": "a"})], [topic.event("d", {"id": 1})])
    story = without_log.with_(table_keys={"delete_mode": "soft"}).story(id=1)
    assert story.outcome is LiveOutcome.UNKNOWN and "delete_mode soft" in story.reasons[0]


def test_a_large_value_that_the_event_did_not_carry(lake: LiveLake) -> None:
    topic = Topic()
    lake.apply([topic.event("c", {"id": 1, "n": "a", "text": "long"})])
    lake.apply([topic.event("u", {"id": 1, "n": "b", "text": UNCHANGED})])
    assert lake.stored_rows()[0]["text"] == "long"
    story = lake.story(id=1)
    assert (place(story), story.kept_columns) == ((0, 1), ("text",))


def test_a_mysql_table(tmp_path: Path) -> None:
    lake, topic = LiveLake(tmp_path, topic=MYSQL), Topic(MYSQL)
    lake.apply([topic.event("c", {"id": 1, "n": "a"})], [topic.event("u", {"id": 1, "n": "b"})])
    story = lake.story(id=1)
    assert (story.outcome, place(story)) == (LiveOutcome.KEPT, (0, 1))
    assert str(story.source.dataset).endswith(":3306/operations.inventory")


def test_a_table_whose_old_commits_are_gone(without_log: LiveLake) -> None:
    """The rows come from the checkpoint. Its files are the ones that delta-rs lists."""
    split = without_log.with_(table_keys={"target": {"partition_by": ["city"]}})
    topic = Topic(key=("id", "city"))
    rows = [{"id": n, "city": "c/d=é" if n % 2 else "a b"} for n in range(COMMITS_AFTER_A_CHECKPOINT)]
    batches = [[topic.event("c", row)] for row in rows]
    batches.append([topic.event("d", rows[0])])
    split.apply(*batches)
    log = split.table / "_delta_log"
    for commit in log.glob("*.json"):  # what the applier's cleanup does after the retention
        commit.unlink()
    listed = split.files()
    for key in (1, 2, COMMITS_AFTER_A_CHECKPOINT - 1):
        story = split.story(id=key)
        assert story.row is not None
        assert f"{split.table}/{story.row.file.path}" in listed
        assert dict(story.key)["id"] == key
    lost = split.story(id=0)
    assert lost.outcome is LiveOutcome.UNKNOWN
    assert "the table does not say what its key is" in lost.reasons[1]


def test_the_command_prints_the_key_and_no_other_value(
    lake: LiveLake, capsys: pytest.CaptureFixture[str]
) -> None:
    topic = Topic()
    lake.apply(
        [topic.event("c", {"id": key, "mail": f"secret{key}@x.com"}) for key in (1, 2)],
        [topic.event("u", {"id": 1, "mail": "secret3@x.com"}), topic.event("d", {"id": 2, "mail": ""})],
    )
    arguments = ["--cdc", str(lake.job_file()), "--connectors", str(KAFKA_VALUES)]
    by_name = {}
    for name in ("silver.orders", "commerce.sales.orders", f"bronze.{ORDERS}"):
        for key in (1, 2):
            assert main(["row", name, f"id={key}", *arguments]) == 0
        by_name[name] = capsys.readouterr().out
    assert len(set(by_name.values())) == 1
    text = by_name["silver.orders"]
    assert "secret" not in text
    (file,) = {story.row.file.path for story in lake.ask(id=1).stories if story.row}
    position = "position {0:020d}.0017000000000{0}".format
    lines = [line for line in text.splitlines() if "written at" not in line and "kept in" not in line]
    assert file in text
    assert lines == [
        f"file{lake.table}  (version 2)",
        "  id=1: in silver",
        f"    made by: update (u), source time 2023-11-14T22:13:20.030000Z, {position(30)}",
        f"    event: topic {ORDERS}, partition 0, offset 2",
        "    source: postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders"
        "  id = 1  (not read: it may have changed or gone since)",
        f"    changes of this key in the change log, which starts on {first_day(lake)}:",
        "      insert (c), source time 2023-11-14T22:13:20.010000Z, partition 0, offset 0",
        "      update (u), source time 2023-11-14T22:13:20.030000Z, partition 0, offset 2",
        f"file{lake.table}  (version 2)",
        "  id=2: not in silver: deleted in the source",
        f"    last change: delete (d), source time 2023-11-14T22:13:20.040000Z, {position(40)}",
        f"    event: topic {ORDERS}, partition 0, offset 3",
        "    source: postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders"
        "  id = 2  (not read: it may have changed or gone since)",
        f"    changes of this key in the change log, which starts on {first_day(lake)}:",
        "      insert (c), source time 2023-11-14T22:13:20.020000Z, partition 0, offset 1",
        "      delete (d), source time 2023-11-14T22:13:20.040000Z, partition 0, offset 3",
    ]


def first_day(lake: LiveLake) -> str:
    return min(folder.name for folder in lake.change_log.iterdir()).removeprefix("_ingest_date=")


def test_a_source_table_that_batch_and_cdc_read(
    lake: LiveLake,
    lake_daily_orders: tuple[Stack, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The same key in two silver tables: the batch answer is as before, and the live one follows."""
    monkeypatch.setenv("DUCKDB_SILVER_CMD", " ".join(silver_command()))
    lake.apply([Topic(key=("order_id",)).event("c", {"order_id": 42, "n": "a"})])
    _, batch = lake_daily_orders
    batch = [*(argument for argument in batch if argument != "--read-lake"), "--engine", "duckdb"]
    live = ["--cdc", str(lake.job_file()), "--connectors", str(KAFKA_VALUES)]
    printed = []
    for arguments in (batch, live, [*batch, *live]):
        assert main(["row", "commerce.sales.orders", "order_id=42", *arguments]) == 0
        printed.append(capsys.readouterr().out)
    assert "bronze: " in printed[0] and "made by: insert (c)" in printed[1]
    assert printed[2] == printed[0] + printed[1]


def test_a_table_that_is_not_there_yet(lake: LiveLake, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["row", "silver.orders", "id=1", "--cdc", str(lake.job_file())]) == 1
    assert "the applier has written nothing to it yet" in capsys.readouterr().err


def applier_offsets(lake: LiveLake, partitions: int = 2) -> list[int | None]:
    """What the applier itself reads from the table, partition by partition."""
    script = (
        "import json, os, sys; from types import SimpleNamespace; from cdc_applier.sink import DeltaSink; "
        "table = SimpleNamespace(name='orders', topic=sys.argv[2]); "
        "sink = DeltaSink(table, sys.argv[1], {}, None, True); "
        "print(json.dumps([sink.applied_offset(p) for p in range(int(sys.argv[3]))]), flush=True); "
        "os._exit(0)"
    )
    command = [*engine_command(*APPLIER), "-c", script, str(lake.table), lake.topic, str(partitions)]
    found = subprocess.run(command, capture_output=True, text=True, check=True, env=engine_environment())
    return list(json.loads(found.stdout.splitlines()[-1]))


def tool_offsets(lake: LiveLake, partitions: int = 2) -> list[int | None]:
    table = LiveTable(LakeDataset(Dataset("file", str(lake.table))))
    return [table.applied_offset(lake.topic, partition) for partition in range(partitions)]


def commit_files(lake: LiveLake) -> list[Path]:
    return sorted((lake.table / "_delta_log").glob("*.json"))


def date_the_commits(lake: LiveLake) -> None:
    """Ten seconds apart: delta-rs finds the version of a time by the times of the files."""
    for number, commit in enumerate(commit_files(lake)):
        os.utime(commit, (FIRST_FILE_S + 10 * number,) * 2)


def restore(lake: LiveLake, version: int, by: str = "version") -> None:
    if by == "version":
        lake.delta(f"table.restore({version})")
        return
    date_the_commits(lake)
    moment = FIRST_FILE_S + 10 * version + 5
    lake.delta(f"import datetime as dt; table.restore(dt.datetime.fromtimestamp({moment}, dt.UTC))")


def history_of_two_partitions(lake: LiveLake) -> Topic:
    """Version 0 creates the table, then: partition 0; both partitions; partition 0."""
    topic = Topic()
    lake.apply([topic.event("c", {"id": 1, "n": "a"})])
    lake.apply([topic.event("u", {"id": 1, "n": "b"}), topic.event("c", {"id": 2, "n": "a"}, partition=1)])
    lake.apply([topic.event("c", {"id": 3, "n": "a"})])
    return topic


@pytest.mark.parametrize("by", ["version", "time"])
def test_after_a_restore_the_table_is_as_far_as_the_applier_says(lake: LiveLake, by: str) -> None:
    history_of_two_partitions(lake)
    assert tool_offsets(lake) == applier_offsets(lake) == [2, 0]
    restore(lake, 1, by)
    assert tool_offsets(lake) == applier_offsets(lake) == [0, -1]
    behind, waiting = lake.story(id=1), lake.story(id=2)
    assert (behind.outcome, waiting.outcome) == (LiveOutcome.BEHIND, LiveOutcome.NOT_APPLIED)
    assert behind.reasons == (
        "partition 0, offset 1 is not applied yet: the table has the changes up to offset 0",
    )
    assert waiting.reasons == (
        "partition 1, offset 0 is not applied yet: the table has nothing of that partition",
    )
    assert lake.story(id=3).outcome is LiveOutcome.NOT_APPLIED


def test_a_restore_of_a_restore_and_the_next_run_of_the_applier(lake: LiveLake) -> None:
    topic = history_of_two_partitions(lake)
    restore(lake, 2)
    after_first = len(commit_files(lake)) - 1
    restore(lake, 1)
    restore(lake, after_first)
    assert tool_offsets(lake) == applier_offsets(lake) == [1, 0]
    lake.apply([topic.event("c", {"id": 4, "n": "a"})])
    assert tool_offsets(lake) == applier_offsets(lake)


def test_a_restore_to_a_version_that_cannot_be_read_is_unknown(lake: LiveLake) -> None:
    history_of_two_partitions(lake)
    restore(lake, 1)
    lake.delta("table.create_checkpoint()")
    newest = max(commit_files(lake)).stem
    for old in (lake.table / "_delta_log").glob("0*"):  # what a cleanup does after the retention
        if not old.name.startswith(newest):
            old.unlink()
    with pytest.raises(subprocess.CalledProcessError):  # the applier cannot go on either
        applier_offsets(lake)
    with pytest.raises(UnresolvedError, match="restored an older one that cannot be read"):
        tool_offsets(lake)
    waiting = lake.story(id=2)
    assert waiting.outcome is LiveOutcome.REMOVED  # by the RESTORE, not "not applied yet"
    assert "how far the table is cannot be read" in waiting.reasons[0]


def test_a_restore_by_time_with_files_that_were_copied_is_unknown(lake: LiveLake) -> None:
    """The times of the files are not in the order of the versions: delta-rs searches them as if they were."""
    history_of_two_partitions(lake)
    restore(lake, 1, "time")
    os.utime(commit_files(lake)[0], (FIRST_FILE_S + 1000,) * 2)
    with pytest.raises(UnresolvedError, match="times of the commit files"):
        tool_offsets(lake)
