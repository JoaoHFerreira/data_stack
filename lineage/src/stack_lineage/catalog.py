"""Turns jobs into lineage, and follows a column through the jobs that wrote its datasets."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from stack_lineage.bronze import BronzeLineage
from stack_lineage.cdc import CdcLineage
from stack_lineage.errors import LineageError
from stack_lineage.mapping import ColumnMapping
from stack_lineage.model import Column, Dataset, Gap, InputField, JobLineage, OutputLineage
from stack_lineage.silver import SilverLineage
from stack_lineage.sources import JobRun
from stack_lineage.specs import BronzeJob, CdcTable, Job, SilverJob, result_columns

ColumnReader = Callable[[Dataset, Job], Sequence[Column] | None]


@dataclass
class ResolvedRun:
    run: JobRun
    lineage: JobLineage


@dataclass
class ColumnTrace:
    """One step back: a column, the inputs of its value, and the same for each input."""

    dataset: Dataset
    column: str
    output: OutputLineage | None  # None for a dataset that no given job writes
    unknown: str | None = None
    parents: list[tuple[InputField, ColumnTrace]] = field(default_factory=list)


class LineageCatalog:
    """The lineage of a set of jobs. ``read_columns`` looks at the files in the lake, if allowed."""

    def __init__(self, runs: Iterable[JobRun], read_columns: ColumnReader | None = None):
        self._read_columns = read_columns
        self._runs = list(runs)
        self.problems = [run for run in self._runs if run.job is None]
        self.resolved = [self._resolve(run) for run in self._runs if run.job is not None]
        self.written = [resolved for resolved in self.resolved if resolved.run.wrote]

    def _resolve(self, run: JobRun) -> ResolvedRun:
        assert run.job is not None
        try:
            if isinstance(run.job, BronzeJob):
                return ResolvedRun(run, BronzeLineage(run.job, self._bronze_columns(run, run.job)).resolve())
            if isinstance(run.job, CdcTable):
                columns = self._read_columns(run.job.target, run.job) if self._read_columns else None
                return ResolvedRun(run, CdcLineage(run.job, columns).resolve())
            return ResolvedRun(run, SilverLineage(run.job, self._mapping(run, run.job)).resolve())
        except LineageError as reason:
            return ResolvedRun(run, _without_answers(run.job, str(reason)))

    def _bronze_columns(self, run: JobRun, job: BronzeJob) -> Sequence[Column] | None:
        written = result_columns(run.result) if run.result else None
        if written is not None:
            return [item.column for item in written]
        return self._read_columns(job.target, job) if self._read_columns else None

    def _mapping(self, run: JobRun, job: SilverJob) -> ColumnMapping:
        written = result_columns(run.result) if run.result else None
        if written is not None:
            return ColumnMapping.from_result(job, written)
        writer = self._bronze_writer(job.source)
        columns = self._written_schema(*writer) if writer else None
        if columns is None and self._read_columns:
            columns = self._read_columns(job.source, job)
        if columns is not None:
            return ColumnMapping.from_bronze(job, columns)
        return ColumnMapping.from_job(job, writer[1].adds_metadata if writer else None)

    def _written_schema(self, run: JobRun, job: BronzeJob) -> Sequence[Column] | None:
        """Names are enough here: a query that lists its columns gives them without any run."""
        return BronzeLineage(job, self._bronze_columns(run, job)).resolve().outputs[0].schema

    def _bronze_writer(self, dataset: Dataset) -> tuple[JobRun, BronzeJob] | None:
        writers = [
            (r, r.job)
            for r in self._runs
            if r.wrote and isinstance(r.job, BronzeJob) and r.job.target == dataset
        ]
        return writers[-1] if writers else None

    def output(self, dataset: Dataset) -> OutputLineage | None:
        """The latest job that writes the dataset wins, as it does in the lake."""
        written = [resolved.lineage.output(dataset) for resolved in self.written]
        return next((output for output in reversed(written) if output is not None), None)

    def find_dataset(self, text: str, inputs_too: bool = False) -> Dataset:
        """A dataset by its full name or by the end of it, such as ``silver/commerce/orders``."""
        outputs = {output.dataset for resolved in self.written for output in resolved.lineage.outputs}
        if inputs_too:
            outputs |= {dataset for resolved in self.written for dataset in resolved.lineage.inputs}
        wanted = text.strip().rstrip("/").replace(".", "/")
        exact = [d for d in outputs if text.rstrip("/") in (str(d), d.name)]
        paths = {d: f"/{d.name}".replace(".", "/") for d in outputs}
        matching = exact or [d for d, path in paths.items() if path.endswith(f"/{wanted}")]
        if len(matching) != 1:
            found = ", ".join(sorted(str(d) for d in matching or outputs)) or "none"
            what = "names more than one dataset" if matching else "is not a dataset of these jobs"
            raise LineageError(f"{text} {what}: {found}")
        return matching[0]

    def trace(self, dataset: Dataset, column: str, exists: bool = False) -> ColumnTrace:
        """``exists``: a job that reads the column proves that the dataset has it."""
        output = self.output(dataset)
        step = ColumnTrace(dataset, column, output)
        if output is None:
            return step
        inputs = output.columns.get(column)
        if inputs is None and exists and output.other_column is not None:
            inputs = output.other_column(column)
        if inputs is None:
            step.unknown = _reason_for(output, column)
            return step
        step.parents = [(found, self.trace(found.dataset, found.column, exists=True)) for found in inputs]
        return step


def _reason_for(output: OutputLineage, column: str) -> str:
    named = [gap.reason for gap in output.gaps if gap.scope == "columns" and gap.column == column]
    if named:
        return named[0]
    if output.schema is not None:
        raise LineageError(f"{output.dataset} has no column {column}")
    general = [gap.reason for gap in output.gaps if gap.scope == "columns" and gap.column is None]
    if general:
        return general[0]
    raise LineageError(f"{output.dataset} has no column {column}")


def _without_answers(job: Job, reason: str) -> JobLineage:
    gaps = (Gap("columns", reason), Gap("rows", reason))
    return JobLineage(job.name, job.layer, job.inputs, (OutputLineage(job.target, gaps=gaps),))
