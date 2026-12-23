"""What can be said about a column name that the jobs do not have, beside the answer "unknown".

A job often copies columns without naming them, so such a column may well exist: the note says what is
known, and suggests a name. It never changes the answer.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from stack_lineage.catalog import LineageCatalog
from stack_lineage.dashboards import TableDefinitions
from stack_lineage.model import Dataset
from stack_lineage.suggest import did_you_mean, near


@dataclass(frozen=True)
class Note:
    text: str
    did_you_mean: tuple[str, ...] = ()


class ColumnNames:
    """The names that the jobs, and the definition of the table when given, have for one dataset."""

    def __init__(self, catalog: LineageCatalog, dataset: Dataset, definitions: TableDefinitions | None):
        output = catalog.output(dataset)
        gaps = [gap.column for gap in output.gaps if gap.scope == "columns"] if output else []
        written = [*(output.columns if output else ()), *(name for name in gaps if name)]
        self.named = tuple(dict.fromkeys([*written, *_read_by_jobs(catalog, dataset)]))
        self._elsewhere = tuple(_read_from_copies(catalog, dataset, {dataset}))
        columns = definitions.columns(dataset) if definitions else None
        self.defined = None if columns is None else tuple(column.name for column in columns)

    def near(self, column: str) -> tuple[str, ...]:
        return near(column, {*self.named, *self._elsewhere, *(self.defined or ())})

    def note(self, column: str) -> Note | None:
        """For an answer that is unknown. None when a job or the definition has the name."""
        if column in self.named or column in (self.defined or ()):
            return None
        found = self.near(column)
        where = "a column that this job names" if self.defined is None else "in the definition of this table"
        return Note(f"{column} is not {where}.{did_you_mean(found)}", found)


def _read_from_copies(catalog: LineageCatalog, dataset: Dataset, seen: set[Dataset]) -> Iterator[str]:
    """Names for a suggestion only: what jobs read from the tables that copy this one without naming."""
    for resolved in catalog.written:
        for output in resolved.lineage.outputs:
            if output.dataset in seen or output.other_column is None:
                continue
            copied = output.other_column("_no_such_column") or ()
            if any(found.dataset == dataset for found in copied):
                seen.add(output.dataset)
                yield from _read_by_jobs(catalog, output.dataset)
                yield from _read_from_copies(catalog, output.dataset, seen)


def _read_by_jobs(catalog: LineageCatalog, dataset: Dataset) -> Iterator[str]:
    """A column that a job reads is there, whether or not the job that writes the table names it."""
    for resolved in catalog.written:
        for output in resolved.lineage.outputs:
            inputs = [found for group in output.columns.values() for found in group]
            yield from (found.column for found in (*inputs, *output.row_inputs) if found.dataset == dataset)
