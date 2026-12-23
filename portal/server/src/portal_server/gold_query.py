"""A recipe as one query of a gold job. See build_gold.py for what it promises."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlglot import exp

from portal_server.clean_tables import WHOLE_NUMBERS, Column, Source
from portal_server.requests import AskedFilter, AskedGroup, AskedMeasure, Recipe, RequestError
from portal_server.words import title_of

DIALECT = "duckdb"
EMPTY = "(empty)"
"""Stands for "nothing written": a key of a gold table is never NULL."""
MOST_DIGITS = 18
# What Airflow and other tools fill in: a value that holds it would not arrive as it was written.
TEMPLATE = re.compile(r"\{\{|\{%|\{#|\$\{")
COMPARE: dict[str, Callable[[exp.Expr, exp.Expr], exp.Expr]] = {
    "is": lambda column, value: exp.EQ(this=column, expression=value),
    "is not": lambda column, value: exp.NullSafeNEQ(this=column, expression=value),
    "at least": lambda column, value: exp.GTE(this=column, expression=value),
    "at most": lambda column, value: exp.LTE(this=column, expression=value),
}


@dataclass(frozen=True)
class Made:
    """A column of the new table."""

    name: str
    sql: exp.Expr
    kind: str
    meaning: str


class Query:
    """The recipe as one SELECT, and what each of its columns is."""

    def __init__(self, recipe: Recipe, source: Source) -> None:
        self._source = source
        self._groups = [(group, source.column(group.column)) for group in recipe.groups]
        self._filters = [(item, source.column(item.column)) for item in recipe.filters]
        self.keys = [self._key(group, column) for group, column in self._groups]
        self.numbers = [self._number(measure) for measure in recipe.measures]
        if not self.keys:
            raise RequestError(
                "Choose at least one split, such as a day. Without one the table would have a single row."
            )
        names = [column.name for column in (*self.keys, *self.numbers)]
        for name in names:
            if names.count(name) > 1:
                raise RequestError(f"{title_of(name)} is there twice. Take one of them out.")
        self._check_currency(recipe.measures)
        self.tables = source.needed([column for _, column in (*self._groups, *self._filters)])

    @property
    def sql(self) -> str:
        return self.select.sql(DIALECT, pretty=True)

    @property
    def select(self) -> exp.Select:
        select = exp.select(*(exp.alias_(item.sql, item.name) for item in (*self.keys, *self.numbers)))
        query = select.from_(exp.to_table(self._source.base.name))
        for table in self.tables:
            if table.join:
                same = exp.EQ(
                    this=exp.column(table.join.by, table=table.name),
                    expression=exp.column(table.join.by, table=table.join.before.name),
                )
                query = query.join(exp.to_table(table.name), on=same, join_type="left")
        if conditions := list(self._conditions()):
            query = query.where(exp.and_(*conditions))
        return query.group_by(*(str(number) for number in range(1, len(self.keys) + 1)))

    @property
    def dates(self) -> list[Column]:
        """The dates that the table is split by: a row without one is on no day."""
        return list(dict.fromkeys(column for _, column in self._groups if column.is_date))

    def _conditions(self) -> Iterator[exp.Expr]:
        for column in self.dates:
            yield exp.Not(this=exp.Is(this=column.sql, expression=exp.null()))
        for item, column in self._filters:
            yield _condition(item, column)

    def _key(self, group: AskedGroup, column: Column) -> Made:
        title = title_of(column.name)
        if group.by and not column.is_date:
            raise RequestError(f"{title} is not a date: it has no {group.by}.")
        if column.is_id or column.is_decimal or column.kind == "double":
            raise RequestError(f"{title} makes no groups. Split by a name or a date.")
        name = _key_name(group, column)
        same = [_key_name(*other) for other in self._groups].count(name)
        if same > 1 and column.table != self._source.base.id:
            name = f"{column.source}_{name}"
        return _period(name, group, column) if column.is_date else _label(name, column)

    def _number(self, measure: AskedMeasure) -> Made:
        base = self._source.base
        if measure.operation == "count":
            count = exp.Count(this=exp.Star())
            return Made(f"number_of_{base.name}", count, "bigint", f"Number of rows of {base.path}")
        column = self._source.column(measure.column or "")
        title = title_of(column.name)
        if column.table != base.id:
            raise RequestError(
                f"{title} belongs to {column.source}, and would count again for each row of {base.name}. "
                f"Start with {column.source} to add it up."
            )
        if not column.is_number or column.is_id:
            raise RequestError(f"{title} is not an amount, so it cannot be added up.")
        return _total(column) if measure.operation == "sum" else _average(column)

    def _check_currency(self, measures: Sequence[AskedMeasure]) -> None:
        """docs/business-rules.md, "Money and currencies"."""
        columns = [self._source.column(measure.column) for measure in measures if measure.column]
        money = [column for column in columns if column.is_money]
        currency = self._source.currency()
        if not money or not currency:
            return
        split = any(group.column == currency for group, _ in self._groups)
        chosen = any(item.column == currency and item.is_ == "is" for item, _ in self._filters)
        if not (split or chosen):
            raise RequestError(
                f"{title_of(money[0].name)} is an amount: split by currency, or choose one with a filter. "
                "Money in two currencies cannot be added up."
            )


# ------------------------------------------------------------------ columns
def _key_name(group: AskedGroup, column: Column) -> str:
    return f"{column.name}_{group.by}" if group.by in ("week", "month") else column.name


def _period(name: str, group: AskedGroup, column: Column) -> Made:
    meaning = _meaning(column)
    if group.by not in ("week", "month"):
        return Made(name, column.day, "date", f"UTC day: {meaning}")
    start = exp.cast(exp.DateTrunc(this=column.day, unit=exp.Literal.string(group.by)), "date")
    return Made(name, start, "date", f"First day (UTC) of the {group.by}: {meaning}")


def _label(name: str, column: Column) -> Made:
    text = column.sql if column.kind == "varchar" else exp.cast(column.sql, "text")
    label = exp.func("COALESCE", text, exp.Literal.string(EMPTY))
    meaning = column.meaning or title_of(column.name)
    return Made(name, label, "varchar", f"{meaning}; {EMPTY} when nothing is written")


def _total(column: Column) -> Made:
    """The sum of whole numbers has a type that Parquet does not have: processors/GOLD_JOB_SPEC.md."""
    kind = "bigint" if column.kind in WHOLE_NUMBERS else _wide(column.kind)
    total = exp.cast(exp.Sum(this=column.sql), kind, dialect=DIALECT)
    return Made(f"total_{column.name}", total, kind, f"Total: {_meaning(column)}")


def _average(column: Column) -> Made:
    kind = _wide(column.kind) if column.is_decimal else "double"
    average = exp.cast(exp.Avg(this=column.sql), kind, dialect=DIALECT)
    return Made(f"average_{column.name}", average, kind, f"Average (never add these up): {_meaning(column)}")


def _meaning(column: Column) -> str:
    return _lower(column.meaning or title_of(column.name))


def _wide(kind: str) -> str:
    """The same decimals, and room for the sum of many rows."""
    digits = re.fullmatch(r"decimal\(\d+,\s*(\d+)\)", kind)
    return f"decimal({MOST_DIGITS},{digits[1]})" if digits else kind


# ------------------------------------------------------------------ values
def _condition(item: AskedFilter, column: Column) -> exp.Expr:
    title = title_of(column.name)
    if TEMPLATE.search(item.value):
        raise RequestError(f"The value for {title} cannot have {{{{, {{%, {{# or ${{ in it.")
    compare = COMPARE[item.is_]
    if column.is_date:
        return compare(column.day, exp.cast(exp.Literal.string(_date(item.value)), "date"))
    if column.is_number:
        return compare(column.sql, _number(item.value, title))
    if item.is_ in ("at least", "at most"):
        raise RequestError(f"{title} is the same or not; it is not more or less.")
    if column.kind == "boolean":
        return compare(column.sql, _yes_or_no(item.value, title))
    # Nothing written and an empty text are the same for a person.
    text = column.sql if item.value else exp.func("COALESCE", column.sql, exp.Literal.string(""))
    return compare(text, exp.Literal.string(item.value))


def _yes_or_no(value: str, title: str) -> exp.Expr:
    if value not in ("true", "false"):
        raise RequestError(f"{title} is true or false.")
    return exp.Boolean(this=value == "true")


def _date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise RequestError("Write the date as year-month-day, such as 2026-05-31.") from None


def _number(value: str, title: str) -> exp.Expr:
    try:
        number = Decimal(value)
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite():
        raise RequestError(f"{title} is a number. Write it like 12 or 12.50.")
    literal = exp.Literal.number(f"{abs(number):f}")
    return exp.Neg(this=literal) if number < 0 else literal


def _lower(text: str) -> str:
    """For the middle of a sentence. A first word in capitals (`UTC day`) stays."""
    return text if text[:2].isupper() else text[:1].lower() + text[1:]
