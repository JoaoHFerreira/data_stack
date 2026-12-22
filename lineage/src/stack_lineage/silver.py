"""Column lineage of a silver job: from the bronze dataset to silver and its quarantine."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import partial

from stack_lineage.errors import UnresolvedError
from stack_lineage.mapping import ColumnMapping
from stack_lineage.model import (
    CONDITIONAL,
    DIRECT,
    FILTER,
    IDENTITY,
    INDIRECT,
    TRANSFORMATION,
    WINDOW,
    Column,
    Dataset,
    Gap,
    InputField,
    JobLineage,
    OutputLineage,
    Transformation,
    unique_inputs,
)
from stack_lineage.predicate import columns_of
from stack_lineage.specs import (
    BRONZE_METADATA,
    PROCESSED_AT,
    RECORD_HASH,
    REJECTION_REASON,
    REMOVING_ACTIONS,
    Rule,
    SilverJob,
)

_COPIED = Transformation(DIRECT, IDENTITY)
_HASHED = Transformation(DIRECT, TRANSFORMATION, "sha256", masking=True)
_TIE = "deduplicate order; a tie is decided by the other columns"


class SilverLineage:
    def __init__(self, job: SilverJob, mapping: ColumnMapping):
        self._job = job
        self._mapping = mapping

    def resolve(self) -> JobLineage:
        columns, gaps = _BusinessColumns(self._job, self._mapping).resolve()
        audit_columns, audit_gaps = self._audit_columns()
        rows = _RowInputs(self._job, self._mapping, "rows")
        rows.add_all_that_remove_rows()
        silver = OutputLineage(
            self._job.target,
            {**columns, **audit_columns},
            unique_inputs(rows.found),
            tuple(dict.fromkeys([*gaps, *audit_gaps, *rows.gaps])),
            self._schema(),
        )
        if not self._mapping.is_complete:
            silver.other_column = partial(_other_column, self._job, self._mapping)
        outputs = [silver]
        if self._job.quarantine is not None:
            outputs.append(self._quarantine(silver, self._job.quarantine))
        return JobLineage(self._job.name, "silver", (self._job.source,), tuple(outputs), self._mapping.bronze)

    def _audit_columns(self) -> tuple[dict[str, tuple[InputField, ...]], list[Gap]]:
        columns: dict[str, tuple[InputField, ...]] = {}
        gaps: list[Gap] = []
        if self._job.keeps_lineage and self._mapping.metadata is None:
            gaps += [Gap("columns", "bronze may not have this column", name) for name in BRONZE_METADATA]
        elif self._job.keeps_lineage:
            present = self._mapping.metadata or ()
            columns |= {name: (InputField(self._job.source, name, _COPIED),) for name in present}
        if self._job.adds_processed_at:
            columns[PROCESSED_AT] = ()
        if self._job.hashes:
            try:
                columns[RECORD_HASH] = self._hashed_inputs()
            except UnresolvedError as reason:
                gaps.append(Gap("columns", str(reason), RECORD_HASH))
        return columns, gaps

    def _hashed_inputs(self) -> tuple[InputField, ...]:
        hashed = self._job.hash_columns
        if hashed is None:
            if not self._mapping.is_complete:
                raise UnresolvedError("it hashes every column, and not all are known")
            hashed = tuple(self._mapping.sources)
        origins = [self._mapping.origin(name) for name in hashed]
        return tuple(InputField(self._job.source, origin.name, _HASHED) for origin in origins)

    def _quarantine(self, silver: OutputLineage, dataset: Dataset) -> OutputLineage:
        """The silver columns, plus the names of all the rules the row broke (``warn`` included)."""
        reason = _RowInputs(self._job, self._mapping, "columns", CONDITIONAL, REJECTION_REASON)
        reason.add_all_rules()
        columns = dict(silver.columns)
        if not reason.gaps:
            columns[REJECTION_REASON] = unique_inputs(reason.found)
        schema = silver.schema and (*silver.schema, Column(REJECTION_REASON, "string"))
        return OutputLineage(dataset, columns, silver.row_inputs, (*silver.gaps, *reason.gaps), schema)

    def _schema(self) -> tuple[Column, ...] | None:
        mapping, job = self._mapping, self._job
        if not mapping.is_complete or (job.keeps_lineage and mapping.metadata is None):
            return None
        columns = [Column(name, job.cast.get(name, c.type)) for name, c in mapping.sources.items()]
        if job.keeps_lineage:
            columns += [mapping.origin(name) for name in mapping.metadata or ()]
        generated = [(job.adds_processed_at, PROCESSED_AT, "timestamp"), (job.hashes, RECORD_HASH, "string")]
        return tuple([*columns, *(Column(name, kind) for present, name, kind in generated if present)])


def _other_column(job: SilverJob, mapping: ColumnMapping, name: str) -> tuple[InputField, ...] | None:
    """A column that the job does not name, asked for by a job that reads it."""
    named = {*mapping.sources, *job.rename, *job.rename.values(), *job.exclude}
    if name in (PROCESSED_AT, RECORD_HASH) or (name in BRONZE_METADATA and not job.keeps_lineage):
        return None  # reserved: only the job itself could have written it
    if any(name != other and name.lower() == other.lower() for other in named):
        return None  # a gold query ignores capitals, so it can mean that column
    try:
        origin = mapping.origin(name)
    except UnresolvedError:
        return None
    return (_BusinessColumns(job, mapping).input_of(name, origin),)


class _BusinessColumns:
    def __init__(self, job: SilverJob, mapping: ColumnMapping):
        self._job = job
        self._mapping = mapping
        self._gaps: list[Gap] = []

    def resolve(self) -> tuple[dict[str, tuple[InputField, ...]], list[Gap]]:
        columns: dict[str, tuple[InputField, ...]] = {}
        for name, origin in self._mapping.sources.items():
            columns[name] = (self.input_of(name, origin),)
        if self._mapping.missing_reason is not None:
            self._gaps.append(Gap("columns", self._mapping.missing_reason))
        return columns, self._gaps

    def input_of(self, name: str, origin: Column) -> InputField:
        return InputField(self._job.source, origin.name, self._transformation(name, origin))

    def _transformation(self, name: str, origin: Column) -> Transformation:
        steps, uncertain = self._cleaning_steps(name, origin)
        if name in self._job.cast:
            steps.append(f"cast to {self._job.cast[name]}")
        if name in self._job.defaults:
            steps.append("default for NULL")
        condition = f"{', '.join(uncertain)} if it is a string, its type is not known" if uncertain else ""
        if steps:
            return Transformation(DIRECT, TRANSFORMATION, ", ".join(filter(None, [*steps, condition])))
        if uncertain:
            self._gaps.append(Gap("transformation", condition, name))
            return Transformation(DIRECT, None, condition)
        return _COPIED

    def _cleaning_steps(self, name: str, origin: Column) -> tuple[list[str], list[str]]:
        """The steps that change the column, and the ones that do so only if it is a string."""
        cleaning = self._job.cleaning
        listed = [step for step, columns in cleaning.items() if columns is not None and name in columns]
        # A step that lists a column which is not a string fails the job.
        is_string = True if listed else origin.is_string
        everywhere = [step for step, columns in cleaning.items() if columns is None]
        if is_string is None:
            return listed, everywhere
        return [step for step in cleaning if step in listed or (is_string and step in everywhere)], []


class _RowInputs:
    """Collects the bronze columns behind filters, rules and deduplication."""

    def __init__(
        self,
        job: SilverJob,
        mapping: ColumnMapping,
        gap_scope: str,
        rule_subtype: str = FILTER,
        gap_column: str | None = None,
    ):
        self._job = job
        self._mapping = mapping
        self._gap_scope = gap_scope
        self._gap_column = gap_column
        self._rule_subtype = rule_subtype
        self.found: list[InputField] = []
        self.gaps: list[Gap] = []

    def add_all_that_remove_rows(self) -> None:
        job = self._job
        if job.where is not None:
            how = Transformation(INDIRECT, FILTER, "source.where")
            self._add_predicate(job.where, self._mapping.bronze_names(), Column, how)
        for text in job.filters:
            self._add_silver_predicate(text, Transformation(INDIRECT, FILTER, "filter"))
        if job.on_cast_error in REMOVING_ACTIONS:
            self._add_names(job.cast, Transformation(INDIRECT, FILTER, f"cast failure ({job.on_cast_error})"))
        for rule in job.rules:
            if rule.removes_rows:
                self._add_rule(rule, f"rule {rule.name} ({rule.action})")
        if job.deduplicate is not None:
            self._add_names(job.deduplicate.keys, Transformation(INDIRECT, WINDOW, "deduplicate key"))
            self._add_names(job.deduplicate.order_by, Transformation(INDIRECT, WINDOW, _TIE))

    def add_all_rules(self) -> None:
        if self._job.on_cast_error != "null":
            self._add_names(self._job.cast, Transformation(INDIRECT, self._rule_subtype, "cast failure"))
        for rule in self._job.rules:
            self._add_rule(rule, f"rule {rule.name}")

    def _add_rule(self, rule: Rule, description: str) -> None:
        how = Transformation(INDIRECT, self._rule_subtype, description)
        if rule.expression is None:
            self._add_names(rule.columns, how)
        else:
            self._add_silver_predicate(rule.expression, how)

    def _add_silver_predicate(self, text: str, how: Transformation) -> None:
        self._add_predicate(text, self._mapping.silver_names(), self._mapping.origin, how)

    def _add_predicate(
        self, text: str, known: frozenset[str] | None, origin: Callable[[str], Column], how: Transformation
    ) -> None:
        try:
            names = columns_of(text, known)
        except UnresolvedError as reason:
            self._add_gap(how, reason)
            return
        self._add_names(names, how, origin)

    def _add_names(
        self, names: Iterable[str], how: Transformation, origin: Callable[[str], Column] | None = None
    ) -> None:
        find = origin or self._mapping.origin
        for name in names:
            try:
                self.found.append(InputField(self._job.source, find(name).name, how))
            except UnresolvedError as reason:
                self._add_gap(how, reason)

    def _add_gap(self, how: Transformation, reason: UnresolvedError) -> None:
        self.gaps.append(Gap(self._gap_scope, f"{how.description}: {reason}", self._gap_column))
