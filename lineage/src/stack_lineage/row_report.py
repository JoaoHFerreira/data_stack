"""The answer for one row as text. Of the row's values it prints the key and the order columns only."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any

from stack_lineage.evidence import StoredRow
from stack_lineage.follow import RowFollower, SourceRow
from stack_lineage.lake import LakeFile, utc_text
from stack_lineage.model import Dataset
from stack_lineage.rows import BronzeRow, Outcome, RowAnswer, RowStory, Winner
from stack_lineage.specs import INGESTED_AT, PROCESSED_AT, REJECTION_REASON

NEVER_THERE = "created or deleted in the source around that run, left out by the bronze query, or never there"


def stored_in(answer: RowAnswer, story: RowStory) -> tuple[str, Dataset]:
    """Where ``story.stored`` is."""
    if story.verdict.outcome is Outcome.KEPT:
        return "silver", answer.silver
    assert answer.quarantine is not None
    return "quarantine", answer.quarantine


def answer_lines(answer: RowAnswer, follower: RowFollower) -> Iterator[str]:
    yield str(answer.silver)
    if not answer.stories:
        yield from _not_in_bronze(answer)
    for story in answer.stories:
        yield from _story_lines(answer, story, follower)
    if answer.rows_without_key:
        yield f"  {answer.rows_without_key} other bronze row(s) have no value for this key in silver:"
        yield "    ask with the bronze dataset and its values, in case the key could not be converted"
    for stored in answer.without_bronze:
        yield f"  in silver: {_stored(answer.silver, stored, follower)}"
        yield f"    {lost_origin(answer, stored)}"
    for stored in answer.earlier_rejections:
        assert answer.quarantine is not None
        yield f"  rejected by an earlier run: {stored.values.get(REJECTION_REASON)}"
        yield f"    {_stored(answer.quarantine, stored, follower)}"


def _not_in_bronze(answer: RowAnswer) -> Iterator[str]:
    yield f"  no row with this key in {answer.bronze}"
    if answer.bronze_runs:
        yield f"    bronze holds the run of {', '.join(utc_text(run) for run in sorted(answer.bronze_runs))}"
    yield f"    {NEVER_THERE}"


def lost_origin(answer: RowAnswer, stored: StoredRow) -> str:
    ingested_at = stored.values.get(INGESTED_AT)
    if ingested_at is None:
        return "bronze row unknown: silver does not say which bronze run it comes from"
    if ingested_at in answer.bronze_runs:
        return "bronze row unknown: the job as given does not make this row from the bronze rows"
    return (
        f"bronze row unknown: it comes from the run of {utc_text(ingested_at)}, which bronze no longer holds"
    )


def _story_lines(answer: RowAnswer, story: RowStory, follower: RowFollower) -> Iterator[str]:
    verdict = story.verdict
    if story.doubt is None:
        yield f"  {verdict.outcome.value}"
    else:
        yield f"  {Outcome.UNKNOWN.value}: {story.doubt}"
        yield f"    the job as given, on the bronze rows of now, would say: {verdict.outcome.value}"
    yield from (f"    {reason}" for reason in verdict.reasons)
    if story.winner is not None:
        yield from _winner_lines(story.winner)
    if story.stored is not None:
        layer, dataset = stored_in(answer, story)
        yield f"    {layer}: {dataset}: {_stored(dataset, story.stored, follower)}"
    elif story.note is not None and story.note != story.doubt:
        yield f"    {story.note}"
    yield f"    {_bronze(answer.bronze, story.row, follower)}"
    yield f"    {_source(follower.source_row(answer, story.row), story.row)}"


def _winner_lines(winner: Winner) -> Iterator[str]:
    place = f"row {winner.row.id.row} of {winner.row.file.path}"
    yield f"    the job kept bronze {place} instead ({winner.verdict.outcome.value})"
    for name, ours, theirs in winner.order:
        yield f"    {name}: {value_text(ours)} here, {value_text(theirs)} there"


def _bronze(dataset: Dataset, row: BronzeRow, follower: RowFollower) -> str:
    when = f", ingested at {utc_text(row.ingested_at)}" if row.ingested_at else ""
    return f"bronze: {dataset}: row {row.id.row} of {row.file.path}{when}{_record(row.file, follower)}"


def _source(source: SourceRow, row: BronzeRow) -> str:
    if source.dataset is None:
        origin = f" ({row.source})" if row.source else ""
        return f"source row unknown: {source.unknown}{origin}"
    where = " AND ".join(f"{name} = {value_text(value)}" for name, value in source.key)
    return f"source: {source.dataset}  {where}  (not read: it may have changed or gone since)"


def _stored(dataset: Dataset, stored: StoredRow, follower: RowFollower) -> str:
    when = stored.values.get(PROCESSED_AT)
    processed = f", processed at {utc_text(when)}" if when else ""
    return f"row {stored.number} of {stored.file.path}{processed}{_record(stored.file, follower)}"


def _record(file: LakeFile, follower: RowFollower) -> str:
    label = follower.record_of(file.run_id)
    return f", run record {label}" if label else ""


def value_text(value: Any) -> str:
    if value is None:
        return "NULL"
    return (
        utc_text(value)
        if isinstance(value, dt.datetime)
        else repr(value)
        if isinstance(value, str)
        else str(value)
    )
