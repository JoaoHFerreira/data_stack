"""Dashboards: the cards of analytics/dashboards, each a query on gold tables.

The metabase chart publishes these files as they are, so no Metabase is asked. A card reads tables as
``<layer>_<domain>.<table>`` (analytics/README.md, "Which dashboards use a table"), in the SQL of Trino.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import TokenType

from stack_lineage.catalog import LineageCatalog
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.model import Column, Dataset, Gap, JobLineage, OutputLineage
from stack_lineage.query import TRINO, QueryLineage, resolve_query
from stack_lineage.sources import read_yaml

DASHBOARD = "dashboard"
_SCHEMA = re.compile(r"(?P<layer>bronze|silver|gold)_(?P<domain>\w+)")
_VARIABLE = re.compile(r"\{\{\s*(\w+)\s*\}\}")  # as analytics/jobs/publish_dashboards.py finds them
_METRIC = re.compile(r"\bmetric\(\s*(\w+)\s*\)")  # as analytics/jobs/publish_dashboards.py finds them
_CHOSEN_VALUE = "a value chosen in the filter"


class TableDefinitions:
    """The columns of analytics/tables. Trino has exactly these, because its tables are made from them."""

    def __init__(self, folder: Path):
        if not folder.is_dir():
            raise LineageError(f"{folder} is not a folder with table definitions")
        self._folder = folder

    def columns(self, dataset: Dataset) -> list[Column] | None:
        """None for a table without a definition."""
        path = self._folder.joinpath(*dataset.name.split("/")[-3:]).with_suffix(".yaml")
        if not path.is_file():
            return None
        try:
            return [Column(str(column["name"])) for column in read_yaml(path)["columns"]]
        except (KeyError, TypeError):
            raise LineageError(f"{path} is not a table definition: it needs `columns` with names") from None


class Metrics:
    """The formulas of analytics/metrics, by the name of the file: `metric(name)` in a card stands for one."""

    def __init__(self, folder: Path | None = None):
        if folder is not None and not folder.is_dir():
            raise LineageError(f"{folder} is not a folder with metrics")
        self._files = {path.stem: path for path in folder.rglob("*.yaml")} if folder else {}

    def fill(self, sql: str) -> str:
        """The query with each formula in its place, in brackets, as the metabase chart sends it."""
        return _METRIC.sub(lambda found: f"({self._formula(found[1])})", sql)

    def _formula(self, name: str) -> str:
        if name not in self._files:
            raise UnresolvedError(f"the metric `{name}` is not among the given metrics")
        formula = read_yaml(self._files[name]).get("formula")
        if not isinstance(formula, str):
            raise UnresolvedError(f"the metric `{name}` has no formula")
        return formula


@dataclass(frozen=True)
class Card:
    """``lineage`` has one output, the card, and the tables that it reads as inputs."""

    name: str
    dashboard: str
    lineage: JobLineage
    tables_unknown: str | None = None  # why ``lineage.inputs`` may not be all of them

    @property
    def output(self) -> OutputLineage:
        return self.lineage.outputs[0]


class DashboardReader:
    """``definitions`` give the columns of a table; without them, the job that writes it does.

    ``metrics`` give the formulas that a card takes by their name.
    """

    def __init__(
        self,
        catalog: LineageCatalog,
        definitions: TableDefinitions | None = None,
        metrics: Metrics | None = None,
    ):
        self._catalog = catalog
        self._metrics = metrics or Metrics()
        self._definitions = definitions

    def read(self, path: Path) -> list[Card]:
        """One dashboard, or every ``.yaml`` below a folder, as the metabase chart takes them."""
        files = sorted(path.rglob("*.yaml")) if path.is_dir() else [path]
        if not files:
            raise LineageError(f"no dashboard below {path}")
        return [card for file in files for card in self._read_dashboard(file)]

    def _read_dashboard(self, path: Path) -> list[Card]:
        content = read_yaml(path)
        try:
            title = str(content["name"])
            variables = [content["filter"]["variable"]] if content.get("filter") else []
            return [self._card(title, card, variables) for card in content["cards"]]
        except (AttributeError, KeyError, TypeError) as error:
            raise LineageError(f"{path} is not a dashboard: {type(error).__name__} {error}") from None

    def _card(self, dashboard: str, card: Mapping[str, Any], variables: Iterable[str]) -> Card:
        name = str(card["name"])
        output = OutputLineage(Dataset(dashboard, name))
        lineage = JobLineage(f"{dashboard}/{name}", DASHBOARD, (), (output,), query_dialect=TRINO)
        try:
            sql = self._metrics.fill(_with_values(card.get("sql"), variables))
        except UnresolvedError as reason:
            output.gaps = _all_unknown(reason)
            return Card(name, dashboard, lineage, str(reason))
        lineage.query = sql
        lineage.inputs, tables_unknown = self._tables(sql)
        try:
            _resolve_columns(resolve_query(sql, TRINO, self._table, self._columns), output)
        except UnresolvedError as reason:
            output.gaps = _all_unknown(reason)
        return Card(name, dashboard, lineage, tables_unknown)

    def _tables(self, sql: str) -> tuple[tuple[Dataset, ...], str | None]:
        """All tables in the text, also when it uses something that hides where its columns come from.

        And why they may not be all of them.
        """
        try:
            queries = [query for query in sqlglot.parse(sql, read=TRINO) if query is not None]
        except SqlglotError:
            return (), "the query cannot be parsed"
        ctes = {cte.alias.lower() for query in queries for cte in query.find_all(exp.CTE)}
        nodes = [node for query in queries for node in query.find_all(exp.Table)]
        found: dict[Dataset, None] = {}
        problems = [] if all(isinstance(q, exp.Query) for q in queries) else ["the query is not one SELECT"]
        for node in (node for node in nodes if node.db or node.name.lower() not in ctes):
            try:
                found[self._table_of(node)] = None
            except UnresolvedError as reason:
                problems.append(str(reason))
        return tuple(found), next(iter(problems), None)

    def _table_of(self, node: exp.Table) -> Dataset:
        if not isinstance(node.this, exp.Identifier):
            raise UnresolvedError("the query reads from a table function")
        if node.catalog:
            raise UnresolvedError("the query reads a table of another database")
        return self._table(node.db.lower() or None, node.name.lower())

    def _table(self, schema: str | None, name: str) -> Dataset:
        found = _SCHEMA.fullmatch(schema or "")
        if found is None:
            written = f"{schema}.{name}" if schema else name
            raise UnresolvedError(f"`{written}` is not written as <layer>_<domain>.<table>")
        try:
            return self._catalog.find_dataset(f"{found['layer']}/{found['domain']}/{name}")
        except LineageError:
            raise UnresolvedError(f"none of the given jobs writes `{schema}.{name}`") from None

    def _columns(self, dataset: Dataset) -> Sequence[Column] | None:
        defined = self._definitions.columns(dataset) if self._definitions else None
        if defined is not None:
            return defined
        written = self._catalog.output(dataset)
        return written.schema if written is not None else None


def _resolve_columns(resolved: QueryLineage, output: OutputLineage) -> None:
    output.row_inputs = resolved.relation.row_inputs
    gaps = list(resolved.row_gaps())
    if not resolved.relation.is_closed:
        gaps.append(Gap("columns", "the card has a `*`, and the columns of the table are not known"))
    for position, (key, column) in enumerate(resolved.relation.columns.items()):
        name = column.name or (key if key in resolved.named_columns else _name_in_trino(position, resolved))
        if name in output.columns or any(gap.column == name for gap in gaps):
            name = f"{name} (column {position + 1})"
        if column.unknown is None:
            output.columns[name] = column.inputs
        else:
            gaps.append(Gap("columns", column.unknown, name))
    output.gaps = tuple(gaps)


def _name_in_trino(position: int, resolved: QueryLineage) -> str:
    """Of a column without alias. Behind a `*` with unknown columns its place, so its name, is not known."""
    return f"_col{position}" if resolved.relation.is_closed else f"(no name, {position + 1})"


def _with_values(sql: Any, variables: Iterable[str]) -> str:
    """The query as Metabase sends it: a text in the place of each variable."""
    if not isinstance(sql, str) or not sql.strip():
        raise UnresolvedError("the card has no `sql`, so what it asks is not known")
    used = _VARIABLE.findall(sql)
    if missing := sorted({*used} - {*variables}):
        raise UnresolvedError(f"no filter of the dashboard sets `{missing[0]}`")
    sent = _VARIABLE.sub(f"'{_CHOSEN_VALUE}'", sql)
    if "{{" in sent or "[[" in sent:
        raise UnresolvedError("it uses something of Metabase other than a plain variable")
    try:
        tokens = sqlglot.tokenize(sent, read=TRINO)
    except SqlglotError:
        raise UnresolvedError("the query cannot be parsed") from None
    if sum(t.token_type == TokenType.STRING and t.text == _CHOSEN_VALUE for t in tokens) != len(used):
        raise UnresolvedError("a variable is inside a text or a comment")
    return sent


def _all_unknown(reason: UnresolvedError) -> tuple[Gap, ...]:
    return (Gap("columns", str(reason)), Gap("rows", str(reason)))
