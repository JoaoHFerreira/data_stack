"""What happened to one bronze row in silver, and where a silver row comes from."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property
from pathlib import Path
from typing import Any

import pyarrow as pa

from stack_lineage.errors import LineageError
from stack_lineage.evidence import StoredRow, StoredTable, matching, typed_key
from stack_lineage.lake import LakeDataset, LakeFile, utc_text
from stack_lineage.model import Dataset
from stack_lineage.replay import BronzeRows, Replay, ReplayedRows, RowId, SilverEngine
from stack_lineage.specs import INGESTED_AT, PROCESSED_AT, REJECTION_REASON, SOURCE, SilverJob

_REASONS = "; "
_SEVERITY = ("fail", "quarantine", "drop")
_MAX_ROWS = 20
_NOT_IN_QUARANTINE = "the quarantine has no equal row: it was removed since, or another job wrote it"


class Outcome(Enum):
    KEPT = "in silver"
    DEDUPLICATED = "not in silver: lost to deduplication"
    FILTERED = "not in silver: removed by a filter"
    NOT_READ = "not in silver: not read"
    DROPPED = "not in silver: dropped by a rule"
    QUARANTINED = "not in silver: in the quarantine"
    FAILED = "not in silver: it stops the job"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class BronzeRow:
    id: RowId
    file: LakeFile
    values: Mapping[str, Any]

    @property
    def ingested_at(self) -> dt.datetime | None:
        value: dt.datetime | None = self.values.get(INGESTED_AT)
        return value

    @property
    def source(self) -> str | None:
        value: str | None = self.values.get(SOURCE)
        return value


@dataclass(frozen=True)
class Verdict:
    """What the job does with a row. ``winner`` is the row that deduplication kept instead."""

    outcome: Outcome
    reasons: tuple[str, ...] = ()
    winner: RowId | None = None


@dataclass(frozen=True)
class Winner:
    row: BronzeRow
    verdict: Verdict
    order: tuple[tuple[str, Any, Any], ...]  # column, value of the lost row, value of the winner


@dataclass(frozen=True)
class RowStory:
    """The answer for one bronze row. ``doubt``: why the lake does not confirm what the job does."""

    row: BronzeRow
    verdict: Verdict
    stored: StoredRow | None = None  # in silver, or in the quarantine
    winner: Winner | None = None
    doubt: str | None = None
    note: str | None = None


@dataclass
class RowAnswer:
    bronze: Dataset
    silver: Dataset
    quarantine: Dataset | None
    stories: list[RowStory] = field(default_factory=list)
    without_bronze: list[StoredRow] = field(default_factory=list)
    earlier_rejections: list[StoredRow] = field(default_factory=list)
    bronze_runs: frozenset[dt.datetime] = frozenset()
    rows_without_key: int = 0  # bronze rows that have no value for the key in silver
    key: tuple[str, ...] | None = None  # bronze names of the key columns, None when not proven


class SilverRows:
    """Follows rows through one silver job. ``folder`` receives a copy of the bronze rows."""

    def __init__(self, job: SilverJob, engine: SilverEngine, folder: Path):
        self._job = job
        self._bronze = BronzeRows(_lake(job.source, job.raw["source"]))
        self._replay = Replay(job, engine, self._bronze, folder)
        self._judge = Judge(job, self._replay)
        self._lake = LakeProof(job, self._replay, self._bronze)

    def follow_silver(self, key: Mapping[str, str]) -> RowAnswer:
        """By the values that a row has in silver, also when it did not get there."""
        values = self._replay.values.silver
        answer = self._answer(values, key)
        answer.without_bronze = _not_shown(self._lake.silver.rows_with(key), answer.stories)
        if self._lake.quarantine is not None:
            answer.earlier_rejections = _not_shown(self._lake.quarantine.rows_with(key), answer.stories)
        return answer

    def follow_bronze(self, key: Mapping[str, str]) -> RowAnswer:
        """By the values that a row has in bronze."""
        found = []
        for file in range(len(self._bronze.files)):
            table = self._bronze.table(file)
            mask = matching(table, typed_key(table, key)).to_pylist()
            found += [RowId(file, row) for row, matches in enumerate(mask) if matches]
        return self._answer_for(found)

    def _answer(self, values: ReplayedRows, key: Mapping[str, str]) -> RowAnswer:
        if not values.ids:
            return self._answer_for([])
        mask = matching(values.table, typed_key(values.table, key)).to_pylist()
        answer = self._answer_for([row for row, matches in zip(values.ids, mask, strict=True) if matches])
        answer.rows_without_key = max(values.table[name].null_count for name in key)
        return answer

    def _answer_for(self, found: list[RowId]) -> RowAnswer:
        if len(found) > _MAX_ROWS:
            raise LineageError(f"{len(found)} bronze rows match: give the whole key")
        job = self._job
        answer = RowAnswer(job.source, job.target, job.quarantine, bronze_runs=self._bronze.ingested)
        answer.stories = [self._story(row) for row in sorted(found)]
        return answer

    def _bronze_row(self, row: RowId) -> BronzeRow:
        return BronzeRow(row, self._bronze.files[row.file], self._bronze.values(row))

    def _story(self, row: RowId) -> RowStory:
        verdict = self._judge.verdict(row)
        bronze = self._bronze_row(row)
        winner = self._winner(row, verdict.winner) if verdict.winner is not None else None
        stored, note = self._lake.stored(row, verdict)
        doubt = self._lake.doubt(bronze.ingested_at, verdict.outcome)
        if verdict.outcome is Outcome.KEPT:
            # The row itself is the proof, when it names its bronze run.
            proven = stored is not None and INGESTED_AT in stored.values
            doubt = None if proven else doubt or note
        return RowStory(bronze, verdict, stored, winner, doubt, note)

    def _winner(self, lost: RowId, winner: RowId) -> Winner:
        assert self._job.deduplicate is not None
        values = self._replay.before_deduplication.silver
        ours, theirs = (values.row(row).to_pylist()[0] for row in (lost, winner))
        order = tuple((name, ours[name], theirs[name]) for name in self._job.deduplicate.order_by)
        return Winner(self._bronze_row(winner), self._judge.verdict(winner), order)


def _not_shown(rows: list[StoredRow], stories: list[RowStory]) -> list[StoredRow]:
    shown = [story.stored for story in stories if story.stored is not None]
    return [row for row in rows if not any(row.is_copy_of(other) for other in shown)]


class Judge:
    """Reads the outcome of a row from the replays. The engine decides; this only looks."""

    def __init__(self, job: SilverJob, replay: Replay):
        self._job = job
        self._replay = replay
        self._actions = {f"cast_failed:{name}": job.on_cast_error for name in job.cast}
        self._actions |= {rule.name: rule.action for rule in job.rules}
        if any(_REASONS in name for name in self._actions):
            raise LineageError(f"a rule name with {_REASONS!r} cannot be told apart in `{REJECTION_REASON}`")

    def verdict(self, row: RowId) -> Verdict:
        complete = self._replay.complete
        if row in complete.silver.index:
            return Verdict(Outcome.KEPT)
        if row in complete.quarantine.index:
            return self._rejected(complete.quarantine.row(row))
        if self._job.deduplicate is not None and row in self._replay.before_deduplication:
            return Verdict(Outcome.DEDUPLICATED, winner=self._winner_over(row))
        return self._never_evaluated(row)

    def _rejected(self, row: pa.Table) -> Verdict:
        names = row[REJECTION_REASON][0].as_py().split(_REASONS)
        worst = next(action for action in _SEVERITY if action in {self._actions[name] for name in names})
        outcome = {"fail": Outcome.FAILED, "quarantine": Outcome.QUARANTINED, "drop": Outcome.DROPPED}[worst]
        return Verdict(outcome, tuple(f"{name} ({self._actions[name]})" for name in names))

    def _winner_over(self, row: RowId) -> RowId:
        assert self._job.deduplicate is not None
        candidates = self._replay.before_deduplication.silver
        lost = candidates.row(row)
        same_key = matching(candidates.table, {name: lost[name][0] for name in self._job.deduplicate.keys})
        rivals = [other for other, same in zip(candidates.ids, same_key.to_pylist(), strict=True) if same]
        (winner,) = [other for other in rivals if other in self._replay.complete]
        return winner

    def _never_evaluated(self, row: RowId) -> Verdict:
        if row not in self._replay.with_filters([], row):
            return Verdict(Outcome.NOT_READ, (f"source.where: {self._job.where}",))
        # Never empty: the filters are joined by AND.
        guilty = [text for text in self._job.filters if row not in self._replay.with_filters([text], row)]
        return Verdict(Outcome.FILTERED, tuple(guilty))


class LakeProof:
    """Whether the tables in the lake are what the replayed job gives on these bronze rows."""

    def __init__(self, job: SilverJob, replay: Replay, bronze: BronzeRows):
        self._job = job
        self._merges = job.target_mode == "merge"
        self._replay = replay
        self._bronze_runs = bronze.ingested
        self._not_written = {
            name for name in (INGESTED_AT, SOURCE) if not job.keeps_lineage or name not in bronze.names
        }
        self.silver = StoredTable(_lake(job.target, job.raw["target"]))
        # The quarantine uses the S3 settings of the target.
        self.quarantine = StoredTable(_lake(job.quarantine, job.raw["target"])) if job.quarantine else None

    def stored(self, row: RowId, verdict: Verdict) -> tuple[StoredRow | None, str | None]:
        """The row in silver or the quarantine, or a note that says it is not there."""
        complete = self._replay.complete
        if verdict.outcome is Outcome.KEPT:
            found = self._like(self.silver, complete.silver.row(row))
            return self._latest(found), None if found else self._not_in_silver()
        if verdict.outcome is Outcome.QUARANTINED and self.quarantine is not None:
            found = self._like(self.quarantine, complete.quarantine.row(row))
            return self._latest(found), None if found else _NOT_IN_QUARANTINE
        return None, None

    def doubt(self, ingested_at: dt.datetime | None, outcome: Outcome) -> str | None:
        """Why the lake does not confirm that the real run did the same."""
        if outcome is Outcome.FAILED:
            wrote = ingested_at in self.silver.ingested
            return "silver holds rows of this bronze run, so another job wrote it" if wrote else None
        if self.silver.is_empty:
            return "silver has no files" + self._because_it_fails()
        if self._job.target_holds_one_run:
            return self._difference
        quarantined = self.quarantine.ingested if self.quarantine else frozenset()
        if ingested_at is None or ingested_at not in self.silver.ingested | quarantined:
            return "nothing in silver shows that it read this bronze run" + self._because_it_fails()
        return None

    @cached_property
    def _difference(self) -> str | None:
        """What is different between silver and the replay of the whole table, None when nothing is."""
        reason = (
            "the job, run again on these bronze rows, does not give this silver table: one of them changed"
        )
        try:
            if self.silver.has_exactly(self._written(self._replay.complete.silver.table)):
                return None
        except LineageError as refused:
            reason = str(refused)
        if self.silver.ingested and not self.silver.ingested & self._bronze_runs:
            made_from = ", ".join(sorted(utc_text(run) for run in self.silver.ingested))
            return (
                f"silver was made from the bronze run of {made_from}, not this one" + self._because_it_fails()
            )
        return reason

    def _because_it_fails(self) -> str:
        failure = self._replay.failure()
        return f"; the job fails on these bronze rows: {failure}" if failure else ""

    def _not_in_silver(self) -> str:
        missing = "the job keeps this row, but silver does not hold it"
        return f"{missing}; merge also compares rows of earlier runs" if self._merges else missing

    def _like(self, table: StoredTable, row: pa.Table) -> list[StoredRow]:
        try:
            return table.rows_like(self._written(row))
        except LineageError:
            return []

    def _written(self, rows: pa.Table) -> pa.Table:
        """The replay always adds the bronze metadata; the job may not."""
        return rows.drop_columns([name for name in self._not_written if name in rows.column_names])

    @staticmethod
    def _latest(rows: list[StoredRow]) -> StoredRow | None:
        return max(rows, key=lambda row: str(row.values.get(PROCESSED_AT)), default=None)


def _lake(dataset: Dataset, block: Mapping[str, Any]) -> LakeDataset:
    return LakeDataset(dataset, block.get("s3"))
