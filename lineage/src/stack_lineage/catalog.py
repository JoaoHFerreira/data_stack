"""Turns jobs into lineage, and follows a column through the jobs that wrote its datasets."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial

from stack_lineage.bronze import BronzeLineage
from stack_lineage.cdc import CdcLineage
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.gold import GoldLineage
from stack_lineage.mapping import ColumnMapping
from stack_lineage.model import Column, Dataset, Gap, InputField, JobLineage, OutputLineage
from stack_lineage.silver import SilverLineage
from stack_lineage.sources import JobRun
from stack_lineage.specs import BronzeJob, CdcTable, GoldJob, Job, SilverJob, result_columns
from stack_lineage.suggest import did_you_mean, likeness, near, nearest

ColumnReader = Callable[[Dataset, Job], Sequence[Column] | None]
TypeReader = Callable[[SilverJob, JobRun], Mapping[str, str]]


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
    """The lineage of a set of jobs. ``read_columns`` looks at the files in the lake, if allowed.

    ``read_raw_types`` gives the types that the bronze columns (by name) had when the silver table was made.
    It is asked for what neither a result line nor ``read_columns`` tells, and leaves out what is not proven.
    """

    def __init__(
        self,
        runs: Iterable[JobRun],
        read_columns: ColumnReader | None = None,
        read_raw_types: TypeReader | None = None,
    ):
        self._read_columns = read_columns
        self._read_raw_types = read_raw_types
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
            if isinstance(run.job, GoldJob):
                return ResolvedRun(run, GoldLineage(run.job, partial(self._gold_input, run.job)).resolve())
            return ResolvedRun(run, SilverLineage(run.job, self._mapping(run, run.job)).resolve())
        except LineageError as reason:
            return ResolvedRun(run, _without_answers(run.job, str(reason)))

    def _bronze_columns(self, run: JobRun, job: BronzeJob) -> Sequence[Column] | None:
        written = result_columns(run.result) if run.result else None
        if written is not None:
            return [item.column for item in written]
        return self._read_columns(job.target, job) if self._read_columns else None

    def _mapping(self, run: JobRun, job: SilverJob) -> ColumnMapping:
        mapping = self._names(run, job)
        if self._read_raw_types and None in job.cleaning.values():  # a step for every column of text
            mapping.add_types(self._read_raw_types(job, run))
        return mapping

    def _names(self, run: JobRun, job: SilverJob) -> ColumnMapping:
        written = result_columns(run.result) if run.result else None
        if written is not None:
            return ColumnMapping.from_result(job, written)
        # The files first: a record of the bronze job can be of a run before the one that wrote them.
        columns = self._read_columns(job.source, job) if self._read_columns else None
        writer = self._bronze_writer(job.source)
        if columns is None and writer:
            columns = self._written_schema(*writer)
        if columns is not None:
            return ColumnMapping.from_bronze(job, columns)
        return ColumnMapping.from_job(job, writer[1].adds_metadata if writer else None)

    def _written_schema(self, run: JobRun, job: BronzeJob) -> Sequence[Column] | None:
        """Names are enough here: a query that lists its columns gives them without any run."""
        lineage = BronzeLineage(job, self._bronze_columns(run, job)).resolve()
        schema = lineage.outputs[0].schema
        # Not in the files but in the names of their folders: silver reads these as text, whatever they were.
        return schema and [replace(c, type="string") if c.name in job.partition_by else c for c in schema]

    def _bronze_writer(self, dataset: Dataset) -> tuple[JobRun, BronzeJob] | None:
        writers = [
            (r, r.job)
            for r in self._runs
            if r.wrote and isinstance(r.job, BronzeJob) and r.job.target == dataset
        ]
        return writers[-1] if writers else None

    def _gold_input(self, job: GoldJob, dataset: Dataset) -> Sequence[Column] | None:
        """The columns that the query finds: those of the files, or of the only job that fills them."""
        writers = [r for r in self._runs if r.wrote and r.job is not None and r.job.target == dataset]
        if any(isinstance(run.job, CdcTable) for run in writers):
            raise UnresolvedError(f"{dataset} is written by CDC, and a gold job refuses a Delta table")
        columns = self._read_columns(dataset, job) if self._read_columns else None
        if columns is not None or not writers:
            return columns
        writer = writers[-1]
        if isinstance(writer.job, SilverJob) and not writer.job.target_holds_one_run:
            return None  # the table can still have columns of an earlier run
        output = self._resolve(writer).lineage.output(dataset)
        return output.schema if output is not None else None

    def output(self, dataset: Dataset) -> OutputLineage | None:
        writer = self.writer(dataset)
        return writer.output(dataset) if writer is not None else None

    def writer(self, dataset: Dataset) -> JobLineage | None:
        """The latest job that writes the dataset wins, as it does in the lake."""
        lineages = (resolved.lineage for resolved in reversed(self.written))
        return next((lineage for lineage in lineages if lineage.output(dataset) is not None), None)

    def find_dataset(self, text: str, inputs_too: bool = False) -> Dataset:
        """A dataset by its full name or by the end of it, such as ``silver/commerce/orders``."""
        outputs = {output.dataset for resolved in self.written for output in resolved.lineage.outputs}
        if inputs_too:
            outputs |= {dataset for resolved in self.written for dataset in resolved.lineage.inputs}
        wanted = text.strip().rstrip("/").replace(".", "/")
        exact = [d for d in outputs if text.rstrip("/") in (str(d), d.name)]
        paths = {d: f"/{d.name}".replace(".", "/") for d in outputs}
        matching = exact or [d for d, path in paths.items() if path.endswith(f"/{wanted}")]
        if not matching:
            raise _no_such_dataset(text, paths)
        if len(matching) > 1:
            found = ", ".join(sorted(str(d) for d in matching))
            raise LineageError(f"{text} names more than one dataset: {found}")
        return matching[0]

    def trace(self, dataset: Dataset, column: str, exists: bool = False) -> ColumnTrace:
        """``exists``: a job that reads the column proves that the dataset has it."""
        output = self.output(dataset)
        if output is None:
            return ColumnTrace(dataset, column, None)
        return self.trace_output(output, column, exists)

    def trace_output(self, output: OutputLineage, column: str, exists: bool = False) -> ColumnTrace:
        """The same for something that no job writes, such as a card of a dashboard."""
        step = ColumnTrace(output.dataset, column, output)
        inputs = inputs_of(output, column, exists)
        if isinstance(inputs, str):
            step.unknown = inputs
            return step
        step.parents = [(found, self.trace(found.dataset, found.column, exists=True)) for found in inputs]
        return step


def inputs_of(output: OutputLineage, column: str, exists: bool = False) -> tuple[InputField, ...] | str:
    """The columns behind one column, or the reason why they are unknown."""
    inputs = output.columns.get(column)
    if inputs is None and exists and output.other_column is not None:
        inputs = output.other_column(column)
    return _reason_for(output, column, exists) if inputs is None else inputs


def _reason_for(output: OutputLineage, column: str, exists: bool) -> str:
    named = [gap.reason for gap in output.gaps if gap.scope == "columns" and gap.column == column]
    general = [gap.reason for gap in output.gaps if gap.scope == "columns" and gap.column is None]
    if named or (general and output.schema is None):
        return (named or general)[0]
    if exists:
        return "a job reads this column, and the job that writes the table does not make it"
    names = [*output.columns, *(found.name for found in output.schema or ())]
    found = near(column, names)
    raise LineageError(
        f"{output.dataset} has no column {column}{'.' if found else ''}{did_you_mean(found)}", found
    )


def _no_such_dataset(text: str, paths: Mapping[Dataset, str]) -> LineageError:
    """A short message with the nearest names. ``paths``: of each dataset, its folders or its table."""
    if not paths:
        return LineageError(f"{text} is not a dataset of these jobs: they have none")
    wanted = text.strip().rstrip("/")
    dotted = "/" not in wanted
    parts = wanted.replace(".", "/").split("/")
    scores: dict[str, float] = {}
    for dataset, path in paths.items():
        # Compared, and suggested, as much of the name as was written.
        end = path.strip("/").split("/")[-len(parts) :]
        written = ".".join(end) if dotted else str(dataset)
        score = max(likeness("/".join(parts), "/".join(end)), likeness(wanted, str(dataset)))
        scores[written] = max(score, scores.get(written, 0.0))
    found = nearest(scores, count=3)
    other = "`stack-lineage columns` without a dataset lists the ones that the jobs write."
    hint = did_you_mean(found) or f" No name is near it: {other}"
    return LineageError(f"{text} is not a dataset of these jobs.{hint}", found)


def _without_answers(job: Job, reason: str) -> JobLineage:
    gaps = (Gap("columns", reason), Gap("rows", reason))
    return JobLineage(job.name, job.layer, job.inputs, (OutputLineage(job.target, gaps=gaps),))
