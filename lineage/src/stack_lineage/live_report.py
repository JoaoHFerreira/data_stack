"""The answer for one row of a CDC table as text. Of the row's values it prints the key only."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Iterator
from typing import Any

from stack_lineage.change_log import DELETE, INSERT, Change
from stack_lineage.follow import SourceRow
from stack_lineage.lake import utc_text
from stack_lineage.live_rows import SNAPSHOT, LiveAnswer, LiveOutcome, LiveStory
from stack_lineage.live_table import LiveRow, LookBack
from stack_lineage.row_report import value_text

_OPERATIONS = {INSERT: "insert", "u": "update", DELETE: "delete", SNAPSHOT: "read by a snapshot"}
_SHOWN_CHANGES = 10


def live_lines(answer: LiveAnswer) -> Iterator[str]:
    yield f"{answer.table}  (version {answer.version})"
    for note in answer.notes:
        yield f"  note: {note}"
    for story in answer.stories:
        yield from _story_lines(answer, story)


def _story_lines(answer: LiveAnswer, story: LiveStory) -> Iterator[str]:
    yield f"  {_key_text(story.key)}: {story.outcome.value}"
    yield from (f"    {reason}" for reason in story.reasons)
    if story.row is not None:
        yield from _row_lines(story.row)
    if story.look_back is not None:
        yield from _look_back_lines(story.look_back)
    yield from _event_lines(answer, story)
    if story.key_change is not None:
        direction = "from" if story.key_change.half.op == INSERT else "to"
        yield f"    the source changed the key {direction} {_key_text(story.key_change.other)}"
    if story.outcome is not LiveOutcome.UNKNOWN or story.source.dataset is not None:
        yield f"    {_source(story.source)}"
    yield from _change_lines(answer, story)


def _row_lines(row: LiveRow) -> Iterator[str]:
    yield f"    silver: {row.file.path}, written at {_time(row.written_at)}"
    if row.is_marked_deleted:
        yield "    its other columns are from before the delete"
    yield f"    made by: {_made_by(row)}"
    if row.op == SNAPSHOT:
        yield "      the row as it was then: the change behind it is older and not known"


def _made_by(change: LiveRow | Change) -> str:
    return f"{_operation(change)}, position {change.position or 'unknown'}"


def _operation(change: LiveRow | Change) -> str:
    name = _OPERATIONS.get(change.op or "", "unknown")
    return f"{name} ({change.op}), source time {_time(change.source_ts)}"


def _look_back_lines(found: LookBack) -> Iterator[str]:
    removal = found.removal
    if removal is None:
        where = f"back to version {found.since}" + (f": {found.stop}" if found.stop else "")
        yield f"    looked in the versions of the table {where}"
        return
    who = "the applier" if removal.is_by_applier else removal.commit.operation
    yield f"    removed in version {removal.commit.version} at {_time(removal.commit.written_at)} by {who}"
    yield f"    before that: {_made_by(removal.row)}"


def _event_lines(answer: LiveAnswer, story: LiveStory) -> Iterator[str]:
    topic = f"topic {story.topic}"
    if story.event is None:
        if story.event_unknown is not None:
            yield f"    event: {topic}, partition and offset unknown: {story.event_unknown}"
            if story.row is not None and story.row.op == INSERT and not story.changes:
                yield "      a row whose key was changed in the source arrives as an insert too"
        return
    event = story.event
    if story.row is None:
        yield f"    last change: {_made_by(event)}"
    yield f"    event: {topic}, partition {event.partition}, offset {event.offset}"
    yield f"      kept in {kept_in(answer, story)}"
    if story.kept_columns:
        yield f"      not in it, so from an earlier change: {', '.join(story.kept_columns)}"


def kept_in(answer: LiveAnswer, story: LiveStory) -> str:
    """The file of the change log that holds the event of the story."""
    event = story.event
    assert event is not None
    file = event.copy_of(story.row.written_at if story.row else None) or event.copies[-1][1]
    log, _ = answer.change_logs[story.topic or ""]
    return f"{log}/{file.path}"


def _change_lines(answer: LiveAnswer, story: LiveStory) -> Iterator[str]:
    if not story.changes:
        return
    _, first_day = answer.change_logs[story.topic or ""]
    yield f"    changes of this key in the change log, which starts on {first_day}:"
    left_out = len(story.changes) - _SHOWN_CHANGES
    if left_out > 0:
        yield f"      {left_out} older"
    yield from (f"      {_change(change)}" for change in story.changes[-_SHOWN_CHANGES:])


def _change(change: Change) -> str:
    return f"{_operation(change)}, partition {change.partition}, offset {change.offset}"


def _source(source: SourceRow) -> str:
    if source.dataset is None:
        return f"source row unknown: {source.unknown}"
    where = " AND ".join(f"{name} = {value_text(value)}" for name, value in source.key)
    return f"source: {source.dataset}  {where}  (not read: it may have changed or gone since)"


def _key_text(key: Iterable[tuple[str, Any]]) -> str:
    return ", ".join(f"{name}={value_text(value)}" for name, value in key)


def _time(moment: dt.datetime | None) -> str:
    return "an unknown time" if moment is None else utc_text(moment)
