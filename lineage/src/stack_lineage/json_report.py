"""The same answers as data (README.md, "Answers as data").

Built from the objects that the text is printed from: nothing is decided here. A new field may be added;
a field that is renamed, removed or changes its meaning raises ``FORMAT``.
"""

from __future__ import annotations

import base64
import datetime as dt
import math
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from stack_lineage.catalog import ColumnTrace
from stack_lineage.change_log import INSERT, Change
from stack_lineage.evidence import StoredRow
from stack_lineage.follow import RowFollower, SourceRow
from stack_lineage.lake import LakeFile, utc_text
from stack_lineage.live_report import kept_in
from stack_lineage.live_rows import LiveAnswer, LiveStory
from stack_lineage.live_table import LiveRow, LookBack
from stack_lineage.model import InputField, OutputLineage
from stack_lineage.notes import Note
from stack_lineage.report import origin_without_column, unknown_rows
from stack_lineage.row_report import NEVER_THERE, lost_origin, stored_in
from stack_lineage.rows import BronzeRow, Outcome, RowAnswer, RowStory
from stack_lineage.specs import PROCESSED_AT, REJECTION_REASON
from stack_lineage.usage import Usage
from stack_lineage.usage_report import NOT_LOOKED_AT, UsageAnswer

FORMAT = 1
_EXACT_IN_EVERY_READER = 2**53  # a larger whole number loses digits in JavaScript and jq

Json = dict[str, Any]


def document(command: str, **content: Any) -> Json:
    return {"format": FORMAT, "command": command, **content}


def trace_fields(trace: ColumnTrace) -> Json:
    """One column and, in ``from``, the columns behind it, back to the start."""
    node: Json = {"dataset": str(trace.dataset), "column": trace.column}
    if trace.unknown is not None:
        return {**node, "status": "unknown", "unknown": trace.unknown}
    if trace.output is None:
        return {**node, "status": "start"}
    if not trace.parents:
        return {**node, "status": "no_input", "origin": origin_without_column(trace.column)}
    parents = [{**trace_fields(parent), "how": _how(found)} for found, parent in trace.parents]
    return {**node, "status": "traced", "from": parents}


def note_fields(note: Note | None) -> Json:
    return {"note": note.text, "didYouMean": list(note.did_you_mean)} if note else {}


def row_deciders(output: OutputLineage) -> Json:
    """``decidedBy`` empty and ``unknown`` empty: every input row stays."""
    return {
        "decidedBy": [_field(found) for found in output.row_inputs],
        "unknown": unknown_rows(output),
    }


def dataset_fields(output: OutputLineage) -> Json:
    """A dataset and its columns, one step back. ``otherColumnsUnknown``: why there can be more."""
    gaps = [gap for gap in output.gaps if gap.scope == "columns"]
    columns = [_step(name, inputs) for name, inputs in output.columns.items()]
    columns += [{"column": g.column, "status": "unknown", "unknown": g.reason} for g in gaps if g.column]
    return {
        "dataset": str(output.dataset),
        "columns": columns,
        "otherColumnsUnknown": [gap.reason for gap in gaps if gap.column is None],
        "rows": row_deciders(output),
    }


def _step(name: str, inputs: tuple[InputField, ...]) -> Json:
    if not inputs:
        return {"column": name, "status": "no_input", "origin": origin_without_column(name)}
    return {"column": name, "status": "traced", "from": [_field(found) for found in inputs]}


def _field(found: InputField) -> Json:
    return {"dataset": str(found.dataset), "column": found.column, "how": _how(found)}


def _how(found: InputField) -> Json:
    """In the words of OpenLineage's column lineage."""
    how = found.how
    return {
        "type": how.type,
        "subtype": how.subtype,
        "description": how.description,
        "masking": how.masking,
    }


def usage_fields(answer: UsageAnswer) -> Json:
    cards = answer.cards
    return document(
        "uses",
        dataset=str(answer.dataset),
        column=answer.column,
        **note_fields(answer.note),
        tables=[{"dataset": str(dataset), **_usage(usage)} for dataset, usage in answer.tables],
        cards=None
        if cards is None
        else [{"dashboard": card.dashboard, "name": card.name, **_usage(usage)} for card, usage in cards],
        notLookedAt=NOT_LOOKED_AT.removeprefix("not looked at: "),
    )


def _usage(usage: Usage) -> Json:
    return {
        "value": usage.values,
        "decidesValue": usage.decided,
        "decidesRows": usage.decides_rows,
        "readsTable": usage.reads_table,
        "unknown": [{"where": doubt.where, "reason": doubt.reason} for doubt in usage.doubts],
    }


def value_fields(column: str, value: Any) -> Json:
    """A value of a row. ``type`` says how to read ``value``; no digit of a number is lost."""
    return {"column": column, "type": _type_of(value), "value": _plain(value)}


def _type_of(value: Any) -> str:
    # In this order: a bool is an int, and a datetime is a date.
    kinds: tuple[tuple[type | tuple[type, ...], str], ...] = (
        (bool, "boolean"),
        (int, "integer"),
        (float, "float"),
        (Decimal, "decimal"),
        (str, "text"),
        ((bytes, bytearray), "bytes"),
        (dt.datetime, "timestamp"),
        (dt.date, "date"),
        (dt.time, "time"),
        (Mapping, "object"),
        ((list, tuple), "list"),
    )
    if value is None:
        return "null"
    return next((name for kind, name in kinds if isinstance(value, kind)), "other")


def _plain(value: Any) -> Any:
    """As JSON can hold it; also inside lists and objects."""
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return value if abs(value) <= _EXACT_IN_EVERY_READER else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    return _as_text_or_nested(value)


def _as_text_or_nested(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")  # every digit, and no exponent
    if isinstance(value, bytes | bytearray):
        return base64.b64encode(value).decode()
    if isinstance(value, dt.datetime):
        return utc_text(value)
    if isinstance(value, Mapping):
        return {str(name): _plain(item) for name, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value.isoformat() if isinstance(value, dt.date | dt.time) else str(value)


def _key(key: Iterable[tuple[str, Any]]) -> list[Json]:
    return [value_fields(name, value) for name, value in key]


def _time(moment: dt.datetime | None) -> str | None:
    return None if moment is None else utc_text(moment)


def _source(source: SourceRow) -> Json:
    """The row of the source database, which is never read."""
    if source.dataset is None:
        return {"unknown": source.unknown}
    return {"dataset": str(source.dataset), "key": _key(source.key)}


def batch_fields(answer: RowAnswer, follower: RowFollower) -> Json:
    """A row of a table that a silver job makes."""
    fields: Json = {
        "kind": "batch",
        "silver": str(answer.silver),
        "bronze": str(answer.bronze),
        "quarantine": str(answer.quarantine) if answer.quarantine else None,
        "bronzeRuns": [utc_text(run) for run in sorted(answer.bronze_runs)],
        "rows": [_story(answer, story, follower) for story in answer.stories],
        "rowsWithoutKey": answer.rows_without_key,
        "inSilverWithoutBronzeRow": [
            {**_stored(stored, follower), "unknown": lost_origin(answer, stored)}
            for stored in answer.without_bronze
        ],
        "rejectedByEarlierRuns": [
            {**_stored(stored, follower), "reason": stored.values.get(REJECTION_REASON)}
            for stored in answer.earlier_rejections
        ],
    }
    if not answer.stories:
        fields["noBronzeRow"] = NEVER_THERE
    return fields


def _story(answer: RowAnswer, story: RowStory, follower: RowFollower) -> Json:
    verdict = story.verdict
    outcome = verdict.outcome if story.doubt is None else Outcome.UNKNOWN
    fields: Json = {"outcome": outcome.name.lower(), "answer": outcome.value}
    if story.doubt is not None:
        fields |= {"unknown": story.doubt, "jobWouldSay": verdict.outcome.name.lower()}
    fields["reasons"] = list(verdict.reasons)
    if story.winner is not None:
        winner = story.winner
        fields["keptInstead"] = {
            "file": winner.row.file.path,
            "row": winner.row.id.row,
            "outcome": winner.verdict.outcome.name.lower(),
            "order": [
                {"column": name, "this": _one(name, ours), "kept": _one(name, theirs)}
                for name, ours, theirs in winner.order
            ],
        }
    if story.stored is not None:
        layer, dataset = stored_in(answer, story)
        fields[layer] = {"dataset": str(dataset), **_stored(story.stored, follower)}
    elif story.note is not None and story.note != story.doubt:
        fields["note"] = story.note
    fields["bronze"] = _bronze(story.row, follower)
    source = _source(follower.source_row(answer, story.row))
    if "unknown" in source and story.row.source:
        source["loadedFrom"] = story.row.source
    return {**fields, "source": source}


def _one(column: str, value: Any) -> Json:
    return {name: found for name, found in value_fields(column, value).items() if name != "column"}


def _record(file: LakeFile, follower: RowFollower) -> Json:
    label = follower.record_of(file.run_id)
    return {"runRecord": label} if label else {}


def _stored(stored: StoredRow, follower: RowFollower) -> Json:
    return {
        "file": stored.file.path,
        "row": stored.number,
        "processedAt": _time(stored.values.get(PROCESSED_AT)),
        **_record(stored.file, follower),
    }


def _bronze(row: BronzeRow, follower: RowFollower) -> Json:
    return {
        "file": row.file.path,
        "row": row.id.row,
        "ingestedAt": _time(row.ingested_at),
        **_record(row.file, follower),
    }


def live_fields(answer: LiveAnswer) -> Json:
    """A row of a table that the CDC applier keeps."""
    return {
        "kind": "live",
        "table": str(answer.table),
        "version": answer.version,
        "notes": list(answer.notes),
        "rows": [_live_story(answer, story) for story in answer.stories],
    }


def _live_story(answer: LiveAnswer, story: LiveStory) -> Json:
    fields: Json = {
        "outcome": story.outcome.name.lower(),
        "answer": story.outcome.value,
        "key": _key(story.key),
        "reasons": list(story.reasons),
    }
    if story.row is not None:
        fields["silver"] = _live_row(story.row)
    if story.look_back is not None:
        fields["lookedBack"] = _look_back(story.look_back)
    fields |= _event(answer, story)
    if story.key_change is not None:
        fields["keyChanged"] = {
            "direction": "from" if story.key_change.half.op == INSERT else "to",
            "key": _key(story.key_change.other),
        }
    fields["source"] = _source(story.source)
    if story.changes:
        _, first_day = answer.change_logs[story.topic or ""]
        fields["changeLog"] = {"startsOn": first_day, "changes": [_change(c) for c in story.changes]}
    return fields


def _made_by(change: LiveRow | Change) -> Json:
    """``operation`` is Debezium's: c insert, u update, d delete, r read by a snapshot."""
    return {"operation": change.op, "sourceTime": _time(change.source_ts), "position": change.position}


def _live_row(row: LiveRow) -> Json:
    return {
        "file": row.file.path,
        "writtenAt": _time(row.written_at),
        "markedDeleted": bool(row.is_marked_deleted),
        **_made_by(row),
    }


def _look_back(found: LookBack) -> Json:
    removal = found.removal
    if removal is None:
        return {"sinceVersion": found.since, "stoppedBecause": found.stop or None}
    return {
        "removedInVersion": removal.commit.version,
        "removedAt": _time(removal.commit.written_at),
        "removedBy": "the applier" if removal.is_by_applier else removal.commit.operation,
        "rowBefore": _made_by(removal.row),
    }


def _event(answer: LiveAnswer, story: LiveStory) -> Json:
    event = story.event
    if event is None:
        if story.event_unknown is None:
            return {}
        return {"event": {"topic": story.topic, "unknown": story.event_unknown}}
    return {
        "event": {
            "topic": story.topic,
            **_change(event),
            "keptIn": kept_in(answer, story),
            "columnsFromEarlierChange": list(story.kept_columns),
        }
    }


def _change(change: Change) -> Json:
    return {**_made_by(change), "partition": change.partition, "offset": change.offset}


def error_fields(message: str, did_you_mean: Iterable[str] = ()) -> Json:
    return {"format": FORMAT, "error": {"message": message, "didYouMean": list(did_you_mean)}}


def warning_fields(job: str, reason: str) -> Json:
    return {"format": FORMAT, "warning": {"job": job, "unknown": reason}}


def unread_jobs(problems: Iterable[tuple[str, str | None]]) -> list[Json]:
    return [{"job": job, "unknown": reason} for job, reason in problems]
