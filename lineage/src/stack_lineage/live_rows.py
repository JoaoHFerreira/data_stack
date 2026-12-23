"""Which change of the source made a row of a CDC table what it is, and why a row is not there.

The applier keeps one row per key and overwrites it, so the answer comes from what it left behind: the
columns ``_cdc_*`` of the row, the change log if the job keeps one, and the versions of the Delta table
that are still on disk. Kafka and the source database are not read.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import cached_property
from typing import Any

from stack_lineage.catalog import LineageCatalog
from stack_lineage.change_log import DELETE, INSERT, Change, ChangeLog
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.follow import SourceRow
from stack_lineage.lake import LakeDataset
from stack_lineage.live_table import NOTHING_APPLIED, LiveRow, LiveTable, LookBack
from stack_lineage.model import Dataset
from stack_lineage.specs import CdcTable

DEFAULT_LOOK_BACK = 1000
SNAPSHOT = "r"
_DERIVED = "~"  # the end of a position that a snapshot row took from the change before it
_MAX_ROWS = 20
_SOURCE_LABEL = re.compile(
    r"^(?P<connector>postgres|mysql)://(?P<prefix>[^/]*)/(?P<database>[^/]*)/(?P<table>.+)$"
)
_NOT_IN_TOPIC_NAMES = re.compile(r"[^A-Za-z0-9._-]")
_NO_CHANGE_LOG = "the table keeps no change log"

Key = Mapping[str, Any]


class LiveOutcome(Enum):
    KEPT = "in silver"
    BEHIND = "in silver, but the change log holds a later change"
    MARKED = "in silver, marked as deleted: it was deleted in the source"
    DELETED = "not in silver: deleted in the source"
    NOT_APPLIED = "not in silver yet"
    REMOVED = "not in silver: something else than the applier removed it"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class KeyChange:
    """The source gave the row another key, which arrives as a delete of one and an insert of the other."""

    half: Change  # the half that this key saw: an insert when `other` is the old key
    other: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class LiveStory:
    """The answer for one key. ``reasons``: why the outcome is not certain, or what it rests on."""

    outcome: LiveOutcome
    key: tuple[tuple[str, Any], ...]
    reasons: tuple[str, ...] = ()
    row: LiveRow | None = None
    event: Change | None = None  # the change that made the row, or that removed it
    event_unknown: str | None = None  # why the change log does not show that event
    kept_columns: tuple[str, ...] = ()  # not in the event, so their value is of an earlier change
    key_change: KeyChange | None = None
    changes: tuple[Change, ...] = ()  # all of this key in the change log, the oldest first
    look_back: LookBack | None = None
    topic: str | None = None
    source: SourceRow = SourceRow(None, unknown="no given topic is the one of this row")


@dataclass
class LiveAnswer:
    table: Dataset
    version: int
    change_logs: Mapping[str, tuple[Dataset, str | None]]  # topic -> its change log and its first day
    stories: list[LiveStory] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class LiveRows:
    """``look_back``: how many versions of a table to read for a row that is gone."""

    def __init__(self, catalog: LineageCatalog, look_back: int = DEFAULT_LOOK_BACK):
        self._look_back = look_back
        self._writers: dict[Dataset, list[CdcTable]] = {}
        for resolved in catalog.written:
            job = resolved.run.job
            if isinstance(job, CdcTable) and job not in self._writers.setdefault(job.target, []):
                self._writers[job.target].append(job)

    def tables_of(self, dataset: Dataset) -> list[Dataset]:
        """The CDC tables behind a silver table, a change log or a source table."""
        return [
            target
            for target, writers in self._writers.items()
            if any(dataset in (target, job.changelog, job.source.table) for job in writers)
        ]

    def follow(self, dataset: Dataset, key: Mapping[str, str]) -> Iterator[LiveAnswer]:
        for target in self.tables_of(dataset):
            writers = self._writers[target]
            table = LiveTable(LakeDataset(target, writers[0].raw.get("s3")))
            yield _LiveQuestion(table, writers, table.typed(key), self._look_back).answer()


class _LiveQuestion:
    """One key in one table."""

    def __init__(self, table: LiveTable, writers: Sequence[CdcTable], key: Key, look_back: int):
        self._table = table
        self._key = key
        self._look_back = look_back
        self._writers = {job.topic: _Writer(job, table) for job in writers}

    def answer(self) -> LiveAnswer:
        rows = self._table.rows_with(self._key)
        if len(rows) > _MAX_ROWS:
            raise LineageError(f"{len(rows)} rows match: give the whole key")
        logs = {topic: (w.log.dataset, w.log.starts) for topic, w in self._writers.items() if w.log}
        answer = LiveAnswer(self._table.dataset, self._table.version, logs, notes=self._notes())
        answer.stories = [self._story_of_row(row, rows) for row in rows]
        for writer in self._writers.values():
            answer.stories += self._stories_of_lost_rows(writer, rows, answer.notes)
        if not answer.stories:
            answer.stories = [self._story_without_change_log()]
        elif rows and not self._is_whole_key and (not logs or self._not_the_key):
            answer.notes.append(f"{self._matched_by}: a row with this value that is gone would not show here")
        return answer

    def _notes(self) -> list[str]:
        if len(self._writers) == 1:
            return []
        topics = ", ".join(self._writers)
        return [f"more than one topic writes this table, and a key that they share is one row: {topics}"]

    @cached_property
    def _is_whole_key(self) -> bool:
        return bool(self._table.merge_columns) and set(self._table.merge_columns) <= set(self._key)

    @property
    def _matched_by(self) -> str:
        named = ", ".join(self._table.merge_columns)
        return f"the applier finds a row by {named}" if named else "the table does not say what its key is"

    @cached_property
    def _not_the_key(self) -> str | None:
        """Only a value of the key cannot change while the row stays the same row."""
        others = [name for name in self._key if name not in self._table.merge_columns]
        return f"{self._matched_by}, not by {others[0]}: that value may have changed" if others else None

    def _story_of_row(self, row: LiveRow, rows: Sequence[LiveRow]) -> LiveStory:
        writer = next((w for w in self._writers.values() if w.wrote(row)), None)
        if writer is None:
            reason = f"the row says that it comes from {row.source}, which is not a topic of the given jobs"
            return LiveStory(LiveOutcome.UNKNOWN, tuple(row.key.items()), (reason,), row)
        story = writer.story_of(row)
        left_behind = self._left_behind(row, rows)
        return replace(story, reasons=(*story.reasons, left_behind)) if left_behind else story

    def _left_behind(self, row: LiveRow, rows: Sequence[LiveRow]) -> str | None:
        """With a partition column that is not in the key, the applier inserts a second row."""
        partitions = self._table.partition_columns

        def without_partition(found: LiveRow) -> Key:
            return {name: value for name, value in found.key.items() if name not in partitions}

        later = [other for other in rows if (other.position or "") > (row.position or "")]
        if not partitions or not any(without_partition(other) == without_partition(row) for other in later):
            return None
        named = ", ".join(partitions)
        return (
            f"another row differs only in {named} and is newer: this one is old, unless {named} is in the key"
        )

    def _stories_of_lost_rows(
        self, writer: _Writer, rows: Sequence[LiveRow], notes: list[str]
    ) -> Iterator[LiveStory]:
        """The keys that the change log knows and the table does not hold."""
        if writer.log is None:
            return
        try:
            changes = writer.log.changes_of(self._key)
        except UnresolvedError as reason:
            if not rows:
                notes.append(f"the change log was not searched: {reason}")
            return
        by_key: dict[tuple[tuple[str, Any], ...], list[Change]] = {}
        for change in changes:
            by_key.setdefault(change.key, []).append(change)
        if len(by_key) > _MAX_ROWS:
            raise LineageError(f"{len(by_key)} keys of the change log match: give the whole key")
        for key, found in by_key.items():
            if not any(dict(key).items() <= row.key.items() for row in rows):
                yield self._explained(writer.story_of_lost(found), key)

    def _explained(self, story: LiveStory, key: tuple[tuple[str, Any], ...]) -> LiveStory:
        """The change log says that the row should be there: perhaps the table says who removed it."""
        if story.outcome is not LiveOutcome.UNKNOWN:
            return story
        look_back = self._table.look_back(dict(key), self._look_back)
        removal = look_back.removal
        by_other = removal is not None and not removal.is_by_applier
        outcome = LiveOutcome.REMOVED if by_other else LiveOutcome.UNKNOWN
        return replace(story, outcome=outcome, look_back=look_back)

    def _story_without_change_log(self) -> LiveStory:
        look_back = self._table.look_back(self._key, self._look_back)
        key = tuple(self._key.items())
        removal = look_back.removal
        if removal is None:
            return LiveStory(LiveOutcome.UNKNOWN, key, self._reasons_for_nothing(), look_back=look_back)
        writer = next((w for w in self._writers.values() if w.wrote(removal.row)), None)
        story = LiveStory(LiveOutcome.UNKNOWN, key, look_back=look_back)
        if writer is not None:
            story = replace(story, topic=writer.job.topic, source=writer.source_row(removal.row.key))
        if not removal.is_by_applier:
            return replace(story, outcome=LiveOutcome.REMOVED)
        doubt = self._doubt_of_removal(writer)
        if doubt:
            return replace(story, reasons=(doubt,))
        return replace(
            story,
            outcome=LiveOutcome.DELETED,
            reasons=("the applier removes a row only for a delete, which is also what a changed key sends",),
            event_unknown=self._why_no_event(),
        )

    def _why_no_event(self) -> str:
        has_log = any(writer.log is not None for writer in self._writers.values())
        return "the change log does not show it" if has_log else _NO_CHANGE_LOG

    def _doubt_of_removal(self, writer: _Writer | None) -> str | None:
        if self._not_the_key:
            return f"{self._not_the_key}, or the row was deleted"
        if writer is not None and writer.job.marks_deleted:
            return "the job keeps deleted rows (delete_mode soft), so it does not say why this one is gone"
        return None

    def _reasons_for_nothing(self) -> tuple[str, ...]:
        reasons = ["no row has this key, and nothing that is left says that one had it"]
        if self._not_the_key:
            reasons.append(self._not_the_key)
        reasons.append("never in the source, not applied yet, or deleted before what is left")
        return (*reasons, *(gap for writer in self._writers.values() for gap in writer.job.missing_rows))


class _Writer:
    """One topic that is applied to the table."""

    def __init__(self, job: CdcTable, table: LiveTable):
        self.job = job
        self._table = table
        self.log = (
            ChangeLog(LakeDataset(job.changelog, job.raw.get("s3")), job.topic) if job.changelog else None
        )

    def wrote(self, row: LiveRow) -> bool:
        label = _SOURCE_LABEL.match(row.source or "")
        if label is None or label["connector"] != self.job.connector:
            return False
        table = (
            label["table"] if self.job.connector == "postgres" else f"{label['database']}.{label['table']}"
        )
        return _NOT_IN_TOPIC_NAMES.sub("_", f"{label['prefix']}.{table}") == self.job.topic

    def source_row(self, key: Key, label: str | None = None) -> SourceRow:
        """The row of the source database. It is not read."""
        found = self.job.source.table
        if found is None:
            return SourceRow(None, unknown=self.job.source.unknown)
        columns = self._key_columns() or self._table.merge_columns or tuple(key)
        named = _SOURCE_LABEL.match(label or "")
        if named and f"{named['database']}.{named['table']}" != found.name:
            return SourceRow(None, unknown=f"the row says {label}, and the connector says {found}")
        return SourceRow(found, tuple((name, key[name]) for name in columns if name in key))

    def _key_columns(self) -> tuple[str, ...]:
        """By the messages: the table does not tell a key column from a partition column."""
        try:
            return self.log.key_columns if self.log else ()
        except UnresolvedError:
            return ()

    def story_of(self, row: LiveRow) -> LiveStory:
        outcome = LiveOutcome.MARKED if row.is_marked_deleted else LiveOutcome.KEPT
        story = LiveStory(
            outcome,
            tuple(row.key.items()),
            row=row,
            event_unknown=_NO_CHANGE_LOG,
            topic=self.job.topic,
            source=self.source_row(row.key, row.source),
        )
        if row.op is None:
            return replace(story, event_unknown="the row does not say which change made it")
        if self.log is None:
            return story
        try:
            return self._with_changes(story, row, self.log)
        except UnresolvedError as reason:
            return replace(story, event_unknown=f"the change log was not searched: {reason}")

    def _with_changes(self, story: LiveStory, row: LiveRow, log: ChangeLog) -> LiveStory:
        columns = [name for name in log.key_columns if name in row.key]
        if len(columns) < len(log.key_columns) or not columns:
            return replace(story, event_unknown="the change log has no message with the key of this table")
        changes = log.changes_of({name: row.key[name] for name in columns})
        event, unknown = self._event_of(row, changes)
        story = replace(story, event=event, event_unknown=unknown, changes=tuple(changes))
        if event is not None:
            kept = () if event.op == DELETE else log.kept_columns(event)
            story = replace(story, kept_columns=kept)
        story = replace(story, key_change=self._key_change(changes, log))
        later = [change for change in changes if (change.position or "") > (row.position or "")]
        if later:
            return replace(story, outcome=LiveOutcome.BEHIND, reasons=(self._why_behind(later[-1]),))
        restarted = _first_out_of_order(changes)
        if event is None or restarted is None or restarted.offset < event.offset:
            return story
        reason = f"{_restart_text(restarted)}, so the applier did not use it"
        return replace(story, outcome=LiveOutcome.BEHIND, reasons=(reason,))

    @staticmethod
    def _event_of(row: LiveRow, changes: Sequence[Change]) -> tuple[Change | None, str | None]:
        """The applier writes one time on the rows and on the events of a batch, so both can be joined."""
        same = [change for change in changes if (change.op, change.position) == (row.op, row.position)]
        in_batch = [change for change in same if change.copy_of(row.written_at)]
        if in_batch:
            return in_batch[-1], None  # of equal positions in a batch the last one wins
        if same and row.position and not row.position.endswith(_DERIVED):
            places = " or ".join(f"partition {c.partition}, offset {c.offset}" for c in same)
            return None, f"the change log holds this change only as read at another time: {places}"
        return None, "the change log does not hold it: it starts later, or its files were deleted"

    @staticmethod
    def _key_change(changes: Sequence[Change], log: ChangeLog) -> KeyChange | None:
        """Two halves at one place of the source's log are one change; more than two prove nothing."""
        half = next((change for change in reversed(changes) if change.op in (INSERT, DELETE)), None)
        others = {other.key for other in log.other_half(half)} if half else set()
        return KeyChange(half, others.pop()) if half and len(others) == 1 else None

    def _why_behind(self, change: Change) -> str:
        place = f"partition {change.partition}, offset {change.offset}"
        try:
            applied = self._table.applied_offset(self.job.topic, change.partition)
        except UnresolvedError as error:
            return f"{place}: how far the table is cannot be read: {error}"
        if applied is None:
            return f"{place}: the table does not say how far that partition is applied"
        if applied == NOTHING_APPLIED:
            return f"{place} is not applied yet: the table has nothing of that partition"
        if change.offset > applied:
            return f"{place} is not applied yet: the table has the changes up to offset {applied}"
        reason = f"the table is past {place} (it is at {applied}) and does not show it"
        if self._table.partition_columns:
            named = ", ".join(self._table.partition_columns)
            return f"{reason}: a change is not applied to a row when {named} is another one in it"
        return f"{reason}: an older change was perhaps sent again, or something else changed the table"

    def story_of_lost(self, changes: Sequence[Change]) -> LiveStory:
        assert self.log is not None
        last = changes[-1]
        story = LiveStory(
            LiveOutcome.UNKNOWN,
            last.key,
            event=last,
            changes=tuple(changes),
            topic=self.job.topic,
            source=self.source_row(dict(last.key)),
            key_change=self._key_change(changes, self.log),
        )
        restarted = _first_out_of_order(changes)
        if restarted is not None:
            story = replace(
                story, reasons=(f"{_restart_text(restarted)}: the last change may be another one",)
            )
        if last.op == DELETE and not self.job.marks_deleted:
            return replace(story, outcome=LiveOutcome.DELETED)
        try:
            applied = self._table.applied_offset(self.job.topic, last.partition)
        except UnresolvedError:
            return replace(story, reasons=(self._why_behind(last),))
        if applied is None or last.offset > applied:
            return replace(story, outcome=LiveOutcome.NOT_APPLIED, reasons=(self._why_behind(last),))
        reason = f"after this change the row should be there, and the table is past it (offset {applied})"
        return replace(story, reasons=(reason,))


def _first_out_of_order(changes: Sequence[Change]) -> Change | None:
    """The first change with an older position than one before it in its partition, and not sent before.

    The positions of a source only go back when its log starts again (cdc/README.md, "Failure scenarios").
    """
    newest: dict[int, str] = {}
    seen = set()
    for change in sorted(changes, key=lambda change: change.offset):
        position = change.position or ""
        is_new = (change.op, position) not in seen
        if position and is_new and position < newest.get(change.partition, ""):
            return change
        seen.add((change.op, position))
        newest[change.partition] = max(position, newest.get(change.partition, ""))
    return None


def _restart_text(change: Change) -> str:
    place = f"partition {change.partition}, offset {change.offset}"
    return f"{place} came later with an older position (a restored source, or a change sent again)"
