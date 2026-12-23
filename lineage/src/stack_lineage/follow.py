"""Follows one key: source row, bronze row, silver or quarantine row, whichever is given first."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stack_lineage.catalog import LineageCatalog, ResolvedRun
from stack_lineage.errors import LineageError
from stack_lineage.model import DIRECT, IDENTITY, Dataset, InputField
from stack_lineage.replay import SilverEngine
from stack_lineage.rows import BronzeRow, RowAnswer, SilverRows
from stack_lineage.specs import BronzeJob, CdcTable, GoldJob, SilverJob

Key = Mapping[str, str]


@dataclass(frozen=True)
class SourceRow:
    """Where to look in the source database. It is not read. ``unknown`` replaces a column not proven."""

    dataset: Dataset | None
    key: tuple[tuple[str, Any], ...] = ()
    unknown: str | None = None


class RowFollower:
    """``engine`` replaces the one that the pipeline or the run record names."""

    def __init__(self, catalog: LineageCatalog, engine: str | None = None, work_dir: Path | None = None):
        self._catalog = catalog
        self._engine = engine
        self._work_dir = work_dir

    def follow(self, dataset_name: str, key: Key) -> Iterator[RowAnswer]:
        dataset = self._catalog.find_dataset(dataset_name, inputs_too=True)
        for resolved in self._latest_silver():
            job = resolved.run.job
            assert isinstance(job, SilverJob)
            if dataset in (job.target, job.quarantine):
                yield self._ask(resolved, job, "silver", key)
                return
        self._refuse_without_silver_job(dataset)
        readers = list(self._readers(dataset, key))
        if not readers:
            raise LineageError(f"none of these jobs makes silver from {dataset}: give the silver job")
        for resolved, job, bronze_key in readers:
            yield self._ask(resolved, job, "bronze", bronze_key)

    def reads(self, dataset: Dataset) -> bool:
        """Whether a batch silver job writes the dataset, or reads it, perhaps through bronze."""
        silver = [resolved.run.job for resolved in self._latest_silver()]
        jobs = [job for job in silver if isinstance(job, SilverJob)]
        read = {job.source for job in jobs}
        tables = {
            table
            for resolved in self._catalog.written
            if isinstance(resolved.run.job, BronzeJob) and resolved.run.job.target in read
            for table in resolved.lineage.inputs
        }
        return dataset in read | tables or any(dataset in (job.target, job.quarantine) for job in jobs)

    def _refuse_without_silver_job(self, dataset: Dataset) -> None:
        writers = [r.run.job for r in self._catalog.written if r.lineage.output(dataset)]
        if any(isinstance(job, CdcTable) for job in writers):
            raise LineageError(f"{dataset} is written by CDC: it has no silver job to run again")
        if any(isinstance(job, GoldJob) for job in writers):
            raise LineageError(f"{dataset} is made by a query, whose rows are not rows of silver")

    def _latest_silver(self) -> list[ResolvedRun]:
        """One per table: the latest job wins, as it does in the lake."""
        found = {}
        for resolved in self._catalog.written:
            if isinstance(resolved.run.job, SilverJob):
                found[resolved.run.job.target] = resolved
        return list(found.values())

    def _readers(self, dataset: Dataset, key: Key) -> Iterator[tuple[ResolvedRun, SilverJob, Key]]:
        """The silver jobs behind a bronze dataset or a source table, with the key in bronze names."""
        silver = self._latest_silver()
        read = {resolved.lineage.inputs[0] for resolved in silver}
        keys = {dataset: key} | dict(self._bronze_keys(dataset, key, read))
        for resolved in silver:
            job = resolved.run.job
            assert isinstance(job, SilverJob)
            if job.source in keys:
                yield resolved, job, keys[job.source]

    def _bronze_keys(self, table: Dataset, key: Key, read: set[Dataset]) -> Iterator[tuple[Dataset, Key]]:
        """The key in each bronze dataset that is made from ``table`` and is ``read`` by a silver job."""
        for resolved in self._catalog.written:
            job = resolved.run.job
            if isinstance(job, BronzeJob) and job.target in read and table in resolved.lineage.inputs:
                yield job.target, self._in_bronze(resolved, table, key)

    @staticmethod
    def _in_bronze(resolved: ResolvedRun, table: Dataset, key: Key) -> Key:
        columns = resolved.lineage.outputs[0].columns
        single = {name: inputs[0] for name, inputs in columns.items() if len(inputs) == 1}
        copied = {name: found for name, found in single.items() if found.dataset == table}
        copies = {found.column: name for name, found in copied.items() if _is_copy(found)}
        missing = [name for name in key if name not in copies]
        if missing:
            raise LineageError(f"{resolved.lineage.name} has no unchanged copy of {table}  {missing[0]}")
        return {copies[name]: value for name, value in key.items()}

    def _ask(self, resolved: ResolvedRun, job: SilverJob, layer: str, key: Key) -> RowAnswer:
        name = self._engine or resolved.run.engine
        if name is None:
            raise LineageError("rows are followed by running the silver job again: say on which --engine")
        engine = SilverEngine.find(name)
        with tempfile.TemporaryDirectory(prefix="stack-lineage-", dir=self._work_dir) as folder:
            rows = SilverRows(job, engine, Path(folder))
            answer = rows.follow_silver(key) if layer == "silver" else rows.follow_bronze(key)
        answer.key = self._key_in_bronze(job, layer, key)
        return answer

    def _key_in_bronze(self, job: SilverJob, layer: str, key: Key) -> tuple[str, ...] | None:
        if layer == "bronze":
            return tuple(key)
        output = self._catalog.output(job.target)
        assert output is not None
        inputs = [output.columns.get(name, ()) for name in key]
        if any(len(found) != 1 or found[0].how.type != DIRECT for found in inputs):
            return None
        return tuple(found[0].column for found in inputs)

    def source_row(self, answer: RowAnswer, row: BronzeRow) -> SourceRow:
        """The row of the source table that ``row`` was copied from, by the columns of the key."""
        if answer.key is None:
            return SourceRow(None, unknown="the bronze columns of the key are not known")
        found = []
        for name in answer.key:
            trace = self._catalog.trace(answer.bronze, name, exists=True)
            if trace.output is None:
                return SourceRow(None, unknown="no bronze job is given")
            if trace.unknown or len(trace.parents) != 1 or not _is_copy(trace.parents[0][0]):
                return SourceRow(None, unknown=trace.unknown or f"{name} is not a copy of one source column")
            found.append((trace.parents[0][0], row.values[name]))
        if len({origin.dataset for origin, _ in found}) != 1:
            return SourceRow(None, unknown="the key comes from more than one source table")
        return SourceRow(found[0][0].dataset, tuple((origin.column, value) for origin, value in found))

    def record_of(self, run_id: str | None) -> str | None:
        """The run record that tells more about a run, if it was given."""
        runs = [resolved.run for resolved in self._catalog.resolved]
        labels = {run.result.get("run_id"): run.label for run in runs if run.result is not None}
        return labels.get(run_id) if run_id else None


def _is_copy(found: InputField) -> bool:
    return found.how.type == DIRECT and found.how.subtype == IDENTITY
