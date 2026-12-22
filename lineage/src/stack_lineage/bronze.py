"""Column lineage of a bronze job: from a database table or query to the bronze dataset."""

from __future__ import annotations

from collections.abc import Sequence

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import (
    DIRECT,
    IDENTITY,
    Column,
    Gap,
    InputField,
    JobLineage,
    OutputLineage,
    Transformation,
)
from stack_lineage.query import QueryLineage, resolve_query
from stack_lineage.specs import BRONZE_METADATA, BronzeJob

_COPIED = Transformation(DIRECT, IDENTITY)
_UNKNOWN_COLUMNS = Gap(
    "columns", "the job names no columns, and neither a result line nor the bronze files were given"
)


class BronzeLineage:
    """``columns``: the output columns, from the result line or the files of a run, if known."""

    def __init__(self, job: BronzeJob, columns: Sequence[Column] | None = None):
        self._job = job
        self._columns = None if columns is None else tuple(columns)

    def resolve(self) -> JobLineage:
        return self._from_table() if self._job.query is None else self._from_query(self._job.query)

    def _from_table(self) -> JobLineage:
        table = self._job.source_table()
        output = OutputLineage(self._job.target, self._metadata_columns(), schema=self._columns)
        lineage = JobLineage(self._job.name, "bronze", (table,), (output,))
        source_columns = self._source_columns()
        if source_columns is None:
            output.gaps = (_UNKNOWN_COLUMNS,)
            output.other_column = lambda name: (InputField(table, name, _COPIED),)
            return lineage
        copied = {c.name: (InputField(table, c.name, _COPIED),) for c in source_columns}
        output.columns = {**copied, **output.columns}
        lineage.input_schema = tuple(Column(c.name) for c in source_columns)
        return lineage

    def _from_query(self, query: str) -> JobLineage:
        output = OutputLineage(self._job.target, self._metadata_columns(), schema=self._columns)
        dialect = self._job.source_type
        lineage = JobLineage(self._job.name, "bronze", (), (output,), query=query, query_dialect=dialect)
        try:
            resolved = resolve_query(query, dialect, self._job.table_dataset)
        except UnresolvedError as reason:
            output.gaps = (Gap("columns", str(reason)), Gap("rows", str(reason)))
            return lineage
        lineage.inputs = resolved.tables
        output.row_inputs = resolved.relation.row_inputs
        self._resolve_columns(resolved, output)
        return lineage

    def _resolve_columns(self, resolved: QueryLineage, output: OutputLineage) -> None:
        written = self._source_columns()
        names = resolved.named_columns if written is None else tuple(c.name for c in written)
        gaps = list(resolved.row_gaps())
        columns: dict[str, tuple[InputField, ...]] = {}
        for name in names:
            found = resolved.column(name)
            if found.unknown is None:
                columns[name] = found.inputs
            else:
                gaps.append(Gap("columns", found.unknown, name))
        if written is None and not resolved.names_all_columns:
            gaps.append(Gap("columns", "the query has a `*` or an expression without alias"))
            output.other_column = lambda name: _known_inputs(resolved, name)
        elif written is None:
            output.schema = tuple(Column(name) for name in (*names, *output.columns))
        output.columns = {**columns, **output.columns}
        output.gaps = tuple(gaps)

    def _source_columns(self) -> tuple[Column, ...] | None:
        if self._columns is None:
            return None
        generated = BRONZE_METADATA if self._job.adds_metadata else ()
        return tuple(c for c in self._columns if c.name not in generated)

    def _metadata_columns(self) -> dict[str, tuple[InputField, ...]]:
        """The run's time and address: values that come from no column."""
        return {name: () for name in BRONZE_METADATA} if self._job.adds_metadata else {}


def _known_inputs(resolved: QueryLineage, name: str) -> tuple[InputField, ...] | None:
    found = resolved.column(name)
    return found.inputs if found.unknown is None else None
