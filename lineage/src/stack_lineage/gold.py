"""Column lineage of a gold job: from the silver datasets, through one DuckDB query, to one table."""

from __future__ import annotations

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import Column, Dataset, Gap, InputField, JobLineage, OutputLineage
from stack_lineage.query import DUCKDB, QueryLineage, SchemaReader, resolve_query
from stack_lineage.scope import QueryColumn
from stack_lineage.specs import GOLD_PROCESSED_AT, GoldJob


class GoldLineage:
    """``read_columns``: the columns of a silver dataset, or None when they are not known."""

    def __init__(self, job: GoldJob, read_columns: SchemaReader = lambda _: None):
        self._job = job
        self._read_columns = read_columns

    def resolve(self) -> JobLineage:
        job, output = self._job, OutputLineage(self._job.target)
        lineage = JobLineage(
            job.name, job.layer, job.inputs, (output,), query=job.query, query_dialect=DUCKDB
        )
        try:
            resolved = resolve_query(job.query, DUCKDB, self._table, self._read_columns)
        except UnresolvedError as reason:
            output.gaps = (Gap("columns", str(reason)), Gap("rows", str(reason)))
        else:
            self._resolve_columns(resolved, output)
        output.columns[GOLD_PROCESSED_AT] = ()
        return lineage

    @staticmethod
    def _resolve_columns(resolved: QueryLineage, output: OutputLineage) -> None:
        output.row_inputs = resolved.relation.row_inputs
        gaps = list(resolved.row_gaps())
        for name in resolved.named_columns:
            found, written = resolved.column(name), resolved.written_name(name)
            if found.unknown is None:
                output.columns[written] = found.inputs
            else:
                gaps.append(Gap("columns", found.unknown, written))
        if resolved.names_all_columns:
            names = [resolved.written_name(name) for name in resolved.named_columns]
            output.schema = tuple(Column(name) for name in (*names, GOLD_PROCESSED_AT))
        else:
            gaps.append(Gap("columns", "the query has a `*` or an expression without alias"))
            output.other_column = lambda name: _known_inputs(resolved.column(name))
        output.gaps = tuple(gaps)

    def _table(self, schema: str | None, name: str) -> Dataset:
        """The query sees its inputs and nothing else."""
        if schema is not None or name not in self._job.tables:
            raise UnresolvedError(f"the query reads `{name}`, which is not one of the inputs")
        return self._job.tables[name]


def _known_inputs(found: QueryColumn) -> tuple[InputField, ...] | None:
    return found.inputs if found.unknown is None else None
