"""What uses a column or a table: every job after it, up to the cards of the dashboards."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache
from itertools import chain

from stack_lineage.catalog import LineageCatalog, inputs_of
from stack_lineage.dashboards import Card
from stack_lineage.model import INDIRECT, Dataset, InputField, JobLineage, OutputLineage

VALUE = "value"
DECIDES = "decides"


@dataclass(frozen=True)
class Doubt:
    """Something that is not known, and could hide a use."""

    where: str
    reason: str


@dataclass(frozen=True)
class Link:
    """How something hangs on the column in question: ``use`` is None when it is not proven that it does."""

    use: str | None = None
    doubts: tuple[Doubt, ...] = ()

    @staticmethod
    def strongest(links: Iterable[Link]) -> Link:
        links = list(links)
        uses = {link.use for link in links}
        use = next((use for use in (VALUE, DECIDES) if use in uses), None)
        return Link(use, tuple(dict.fromkeys(doubt for link in links for doubt in link.doubts)))


@dataclass
class Usage:
    """What a table or a card does with the column; without a column, whether it reads the table."""

    values: list[str] = field(default_factory=list)
    decided: list[str] = field(default_factory=list)
    decides_rows: bool = False
    reads_table: bool = False
    doubts: tuple[Doubt, ...] = ()

    @property
    def is_used(self) -> bool:
        return bool(self.values or self.decided) or self.decides_rows or self.reads_table


@dataclass(frozen=True)
class _Origins:
    """All datasets behind one. ``doubts``: why there can be more."""

    datasets: frozenset[Dataset] = frozenset()
    doubts: tuple[Doubt, ...] = ()


class UsageFinder:
    """Follows every column back, and looks whether it meets ``column`` of ``dataset`` on its way."""

    def __init__(self, catalog: LineageCatalog, cards: Iterable[Card], dataset: Dataset, column: str | None):
        """``column`` None: whatever reads the table."""
        self._catalog = catalog
        self._cards = list(cards)
        self._dataset = dataset
        self._column = column
        jobs = [resolved.lineage for resolved in catalog.written]
        self._sources = {d for lineage in jobs if _reads_databases(lineage) for d in lineage.inputs}
        self._outputs = [output for lineage in jobs for output in lineage.outputs]
        self._outputs += [card.output for card in self._cards]
        # Every column that is made from a dataset asks about it again.
        self._origins = cache(self._find_origins)
        self._column_link = cache(self._find_column_link)
        self._rows_link = cache(self._find_rows_link)

    def names_the_column(self) -> bool:
        """False when no job or card lists the column or needs it: maybe the table does not have it."""
        output = self._catalog.output(self._dataset)
        if output is not None and self._column in output.columns:
            return True
        fields = {(found.dataset, found.column) for found in self._fields_read()}
        return any(self._column_link(dataset, column).use == VALUE for dataset, column in fields)

    def tables(self) -> Iterator[tuple[Dataset, Usage]]:
        """In the order of the jobs. The quarantine and the change log go with their table."""
        for dataset in dict.fromkeys(
            resolved.lineage.outputs[0].dataset for resolved in self._catalog.written
        ):
            writer = self._catalog.writer(dataset)
            assert writer is not None
            if dataset != self._dataset:
                yield dataset, self._usage(writer, writer.outputs[0])

    def cards(self) -> Iterator[tuple[Card, Usage]]:
        for card in self._cards:
            usage = self._usage(card.lineage, card.output)
            if card.tables_unknown and not usage.reads_table:
                usage.doubts = (Doubt("its tables", card.tables_unknown), *usage.doubts)
            yield card, usage

    def _usage(self, lineage: JobLineage, output: OutputLineage) -> Usage:
        origins = self._origins_of(lineage)
        reads = self._dataset in origins.datasets
        if self._column is None:
            return Usage(reads_table=reads, doubts=() if reads else origins.doubts)
        if not reads and not origins.doubts:
            return Usage()
        links = {name: self._link(output, name) for name in self._names_of(output)}
        rows = self._rows_of(lineage, output)
        unnamed = [gap.reason for gap in output.gaps if gap.scope == "columns" and gap.column is None]
        others = Link(doubts=tuple(Doubt("other columns", reason) for reason in unnamed))
        return Usage(
            [name for name, link in links.items() if link.use == VALUE],
            [name for name, link in links.items() if link.use == DECIDES],
            decides_rows=rows.use is not None,
            doubts=Link.strongest([*links.values(), rows, others]).doubts,
        )

    def _names_of(self, output: OutputLineage) -> list[str]:
        """The columns that a job names or needs, and the copy that a job makes without naming it."""
        unknown = [gap.column for gap in output.gaps if gap.scope == "columns" and gap.column]
        needed = {found.column for found in self._fields_read() if found.dataset == output.dataset}
        has_copy = self._column and output.other_column and output.other_column(self._column)
        copy = [self._column] if self._column and has_copy else []
        return list(dict.fromkeys([*output.columns, *unknown, *sorted(needed), *copy]))

    def _fields_read(self) -> Iterator[InputField]:
        for output in self._outputs:
            yield from chain(*output.columns.values(), output.row_inputs)

    def _link(self, output: OutputLineage, column: str) -> Link:
        inputs = inputs_of(output, column, exists=True)
        if isinstance(inputs, str):
            return Link(doubts=(Doubt(f"{output.dataset}  {column}", inputs),))
        return Link.strongest(self._link_through(found) for found in inputs)

    def _link_through(self, found: InputField) -> Link:
        link = self._column_link(found.dataset, found.column)
        return Link(DECIDES, link.doubts) if link.use and found.how.type == INDIRECT else link

    def _find_column_link(self, dataset: Dataset, column: str) -> Link:
        if dataset == self._dataset:
            return Link(VALUE if column == self._column else None)
        if not self._can_come_from_it(dataset):
            return Link()
        output = self._catalog.output(dataset)
        return Link(doubts=self._origins(dataset).doubts) if output is None else self._link(output, column)

    def _find_rows_link(self, dataset: Dataset) -> Link:
        """Whether the column decides which rows of the dataset there are."""
        if dataset == self._dataset or not self._can_come_from_it(dataset):
            return Link()
        lineage, output = self._catalog.writer(dataset), self._catalog.output(dataset)
        if lineage is None or output is None:
            return Link(doubts=self._origins(dataset).doubts)
        return self._rows_of(lineage, output)

    def _rows_of(self, lineage: JobLineage, output: OutputLineage) -> Link:
        unknown = [gap.reason for gap in output.gaps if gap.scope == "rows"]
        doubts = tuple(Doubt(f"the rows of {output.dataset}", reason) for reason in unknown)
        links = [self._link_through(found) for found in output.row_inputs]
        return Link.strongest([*links, *map(self._rows_link, lineage.inputs), Link(doubts=doubts)])

    def _can_come_from_it(self, dataset: Dataset) -> bool:
        origins = self._origins(dataset)
        return self._dataset in origins.datasets or bool(origins.doubts)

    def _find_origins(self, dataset: Dataset) -> _Origins:
        lineage = self._catalog.writer(dataset)
        if lineage is not None:
            return self._origins_of(lineage)
        if dataset in self._sources or dataset == self._dataset:
            return _Origins()
        return _Origins(doubts=(Doubt(str(dataset), "none of the given jobs writes it"),))

    def _origins_of(self, lineage: JobLineage) -> _Origins:
        behind = [self._origins(dataset) for dataset in lineage.inputs]
        doubts = [doubt for origins in behind for doubt in origins.doubts]
        if self._catalog.writer(self._dataset) is None:
            doubts += _doubts_about_the_source(lineage)
        datasets = frozenset(lineage.inputs).union(*(origins.datasets for origins in behind))
        return _Origins(datasets, tuple(dict.fromkeys(doubts)))


def _reads_databases(lineage: JobLineage) -> bool:
    return lineage.layer == "bronze" or lineage.is_stream


def _doubts_about_the_source(lineage: JobLineage) -> Iterator[Doubt]:
    """A query that is not understood in full, or a topic without a connector, can hide a source table."""
    is_certain = bool(lineage.inputs) and lineage.query is None
    if _reads_databases(lineage) and not is_certain:
        output = lineage.outputs[0]
        yield from (Doubt(f"what {output.dataset} reads", gap.reason) for gap in output.gaps)
