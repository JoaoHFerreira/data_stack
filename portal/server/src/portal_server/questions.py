"""A person's choice for one gold table, as SQL for Trino. Same idea as `toSql` in portal/src/lib/engine.ts.

The page sends names and values, never SQL. A name is used only when the catalog has it and it may be asked;
a value becomes a text or a date. What is not allowed is a `QuestionError`, a sentence for the person.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from portal_server.connectors import CATALOG
from portal_server.gold_sql import Parts, read_totals
from portal_server.shared_numbers import AMOUNT, SharedNumber

Json = dict[str, Any]
CURRENCY = "currency"
PATH_SLASHES = 2  # layer/domain/table
MOST_RESULTS = 1000
MOST_ROWS = 50
MOST_VALUES = 200
SIGNS = {"is": "=", "is not": "IS DISTINCT FROM", "at least": ">=", "at most": "<="}
SPLITS = {"varchar": "text", "date": "date"}

Name = Annotated[str, Field(max_length=200)]
Label = Annotated[str, Field(max_length=500)] | None


class QuestionError(Exception):
    """The question cannot be asked. The message says why, in words."""


class _Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Measure(_Choice):
    operation: Literal["count", "sum", "average", "shared"]
    """`shared`: `column` is the name of a number of analytics/metrics. The page never sends its formula."""
    column: Name = ""


class Group(_Choice):
    column: Name
    by: Literal["day", "week", "month"] | None = None


class Filter(_Choice):
    column: Name
    is_: Literal["is", "is not", "at least", "at most"] = Field(alias="is")
    value: Name


class Recipe(_Choice):
    """`Recipe` in portal/src/types.ts."""

    base: Name
    measures: Annotated[list[Measure], Field(max_length=20)]
    groups: Annotated[list[Group], Field(max_length=10)]
    filters: Annotated[list[Filter], Field(max_length=10)]


@dataclass(frozen=True)
class GoldTable:
    """What may be asked about a gold table."""

    id: str
    path: str
    keys: tuple[str, ...]
    columns: tuple[str, ...]
    """The ones a person may see."""
    splits: dict[str, str]
    """Column -> "text" or "date"."""
    totals: dict[str, Parts]
    money: frozenset[str]
    shared: Mapping[str, SharedNumber] = field(default_factory=dict)

    @property
    def schema(self) -> str:
        """`gold/shop/sales` in the lake is `gold_shop.sales` in SQL: analytics/README.md."""
        layer, domain, _ = self.path.split("/")
        return f"{layer}_{domain}"

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    def is_money(self, name: str) -> bool:
        """The unit alone is no guard, because a person can get it wrong: the columns count too."""
        number = self.shared.get(name)
        if number is None:
            return name in self.money
        return number.unit == AMOUNT or bool(self.money.intersection(number.columns))

    def splits_of(self, number: SharedNumber) -> list[str]:
        return [name for name in number.split_by if name in self.splits]

    @property
    def sql(self) -> str:
        return ".".join(map(quoted, (CATALOG, self.schema, self.name)))


def gold_table(table: Json) -> GoldTable | None:
    """None: not a gold table, or nobody has written down what is personal in it."""
    if table["layer"] != "gold" or not table.get("described") or "sql" not in table:
        return None
    if table["path"].count("/") != PATH_SLASHES:
        return None
    columns = [c for c in table["columns"] if not c.get("personal") and not c["name"].startswith("_")]
    keys = tuple(column["name"] for column in table["columns"] if column.get("key"))
    seen = {column["name"]: column["stored"] for column in columns}
    totals = {name: parts for name, parts in read_totals(table["sql"], keys).items() if name in seen}
    splits = {name: SPLITS[kind] for name, kind in seen.items() if kind in SPLITS}
    # "The currency is part of the key of every table with money": docs/business-rules.md.
    money = {name for name in totals if seen[name].startswith("decimal")} if CURRENCY in keys else set()
    return GoldTable(table["id"], table["path"], keys, tuple(seen), splits, totals, frozenset(money))


class Question:
    def __init__(self, table: GoldTable, recipe: Recipe) -> None:
        self._table = table
        self._numbers = [self._number(measure) for measure in recipe.measures]
        self._groups = [self._group(group) for group in recipe.groups]
        self._conditions = [self._condition(item) for item in recipe.filters]
        if not self._numbers:
            raise QuestionError("Choose at least one number.")
        self._check_currency(recipe)

    def result(self) -> str:
        """One row for each combination of the splits, newest first; one more than is shown."""
        groups = [f"{group.sql} AS {quoted(group.name)}" for group in self._groups]
        numbers = [self._calculated(name) for name in self._numbers]
        order = [
            f"{number}{' DESC' if group.is_date else ''}" for number, group in enumerate(self._groups, 1)
        ]
        positions = ", ".join(str(number) for number in range(1, len(self._groups) + 1))
        return self._select(
            [*groups, *numbers],
            self._conditions,
            [f"GROUP BY {positions}", f"ORDER BY {', '.join(order)}"] if groups else [],
            MOST_RESULTS + 1,
        )

    def total(self, labels: Sequence[Label]) -> str:
        """For one row of the result: how many rows of the table, each number, and what it is made of."""
        numbers = [self._calculated(name) for name in self.needed]
        return self._select(['count(*) AS "rows"', *numbers], self._behind(labels))

    def rows(self, labels: Sequence[Label]) -> str:
        """The rows of the table behind one row of the result."""
        dates = [name for name in self._table.keys if self._table.splits.get(name) == "date"]
        others = [name for name in self._table.keys if name not in dates]
        order = [f"{quoted(name)} DESC" for name in dates] + [quoted(name) for name in others]
        columns = [quoted(name) for name in self._table.columns]
        tail = [f"ORDER BY {', '.join(order)}"]
        return self._select(columns, self._behind(labels), tail, MOST_ROWS)

    @property
    def needed(self) -> list[str]:
        """The numbers of the question and those they are made of."""
        parts = [part for name in self._numbers for _, part in self.numbers[name]]
        return list(dict.fromkeys([*self._numbers, *parts]))

    @property
    def numbers(self) -> dict[str, Parts]:
        shared = {name: number.columns for name, number in self._table.shared.items()}
        return {
            name: tuple((1, part) for part in shared[name]) if name in shared else self._table.totals[name]
            for name in self._numbers
        }

    def _calculated(self, name: str) -> str:
        shared = self._table.shared.get(name)
        # As the publishing of a dashboard does it: in brackets.
        return f"({shared.formula}) AS {quoted(name)}" if shared else f"sum({quoted(name)}) AS {quoted(name)}"

    def _select(
        self, columns: list[str], conditions: list[str], tail: Sequence[str] = (), limit: int | None = None
    ) -> str:
        lines = ["SELECT\n  " + ",\n  ".join(columns), f"FROM {self._table.sql}"]
        lines += ["WHERE " + "\n  AND ".join(conditions)] if conditions else []
        return "\n".join([*lines, *tail, *([f"LIMIT {limit}"] if limit else [])])

    def _behind(self, labels: Sequence[Label]) -> list[str]:
        if len(labels) != len(self._groups):
            raise QuestionError("This row does not belong to the question.")
        same = [
            f"{group.sql} IS NULL" if label is None else f"{group.sql} = {literal(label, group.is_date)}"
            for group, label in zip(self._groups, labels, strict=True)
        ]
        return [*self._conditions, *same]

    def _column(self, reference: str) -> str:
        """`table-id.column` in the page. Only of this table: gold tables are not combined."""
        table, _, name = reference.partition(".")
        if table != self._table.id or name not in self._table.columns:
            raise QuestionError("This column cannot be asked.")
        return name

    def _number(self, measure: Measure) -> str:
        if measure.operation == "shared":
            table, _, name = measure.column.partition(".")
            if table != self._table.id or name not in self._table.shared:
                raise QuestionError("This number cannot be asked of this table.")
            return name
        name = self._column(measure.column)
        if measure.operation != "sum" or name not in self._table.totals:
            raise QuestionError("Only totals can be asked: an average of averages would be wrong.")
        return name

    def _split(self, reference: str) -> tuple[str, bool]:
        name = self._column(reference)
        if name not in self._table.splits:
            raise QuestionError("Split and filter by a name or a date.")
        for number in (self._table.shared[each] for each in self._numbers if each in self._table.shared):
            if name not in number.split_by:
                allowed = ", ".join(self._table.splits_of(number))
                raise QuestionError(f"{number.title} can be split and filtered only by {allowed}.")
        return name, self._table.splits[name] == "date"

    def _group(self, group: Group) -> _Group:
        name, is_date = self._split(group.column)
        if not is_date or group.by in (None, "day"):
            return _Group(name, quoted(name), is_date)
        return _Group(f"{name}_{group.by}", f"date_trunc('{group.by}', {quoted(name)})", is_date)

    def _condition(self, item: Filter) -> str:
        name, is_date = self._split(item.column)
        if not is_date and item.is_ not in ("is", "is not"):
            raise QuestionError("A name is the same or not; it is not more or less.")
        return f"{quoted(name)} {SIGNS[item.is_]} {literal(item.value, is_date)}"

    def _check_currency(self, recipe: Recipe) -> None:
        reference = f"{self._table.id}.{CURRENCY}"
        one = any(item.column == reference and item.is_ == "is" for item in recipe.filters)
        split = any(group.column == reference for group in recipe.groups)
        if any(map(self._table.is_money, self._numbers)) and not (one or split):
            raise QuestionError(
                "Split by currency, or choose one: money in two currencies cannot be added up."
            )


@dataclass(frozen=True)
class _Group:
    name: str
    sql: str
    is_date: bool


def values(table: GoldTable, name: str) -> str:
    """What a filter on a name can be."""
    if table.splits.get(name) != "text":
        raise QuestionError("This column has no list of names.")
    column = quoted(name)
    return (
        f"SELECT DISTINCT {column} FROM {table.sql} WHERE {column} IS NOT NULL ORDER BY 1 LIMIT {MOST_VALUES}"
    )


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(value: str, is_date: bool) -> str:
    if not is_date:
        return "'" + value.replace("'", "''") + "'"
    try:
        return f"DATE '{date.fromisoformat(value).isoformat()}'"
    except ValueError:
        raise QuestionError("Write the date as year-month-day, such as 2026-05-31.") from None
