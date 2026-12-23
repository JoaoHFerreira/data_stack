"""The clean tables that a new gold table can read, and the way from the first to the others."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from sqlglot import exp

from portal_server.requests import Json, RequestError

CURRENCY = "currency"
DATES = ("date", "timestamp")
WHOLE_NUMBERS = ("integer", "bigint")
# A decimal is an amount of money, unless its name says what else it measures.
OTHER_UNITS = re.compile(
    r"_(kg|g|lb|km|m|cm|mm|l|ml|hours|minutes|seconds|days|percent|pct|rate|ratio|share)$"
)


@dataclass(frozen=True)
class Column:
    """A column of a clean table, as the catalog knows it."""

    table: str
    """The id of its table."""
    source: str
    """The name of its table in the query."""
    name: str
    kind: str
    meaning: str
    key: bool
    """It names each row of its table, alone or with others."""
    names_a_row: bool
    """It does so alone."""
    personal: bool

    @property
    def sql(self) -> exp.Expr:
        return exp.column(self.name, table=self.source)

    @property
    def day(self) -> exp.Expr:
        """Days are UTC: docs/business-rules.md."""
        if self.kind == "date":
            return self.sql
        return exp.cast(exp.AtTimeZone(this=self.sql, zone=exp.Literal.string("UTC")), "date")

    @property
    def is_date(self) -> bool:
        return self.kind in DATES

    @property
    def is_decimal(self) -> bool:
        return self.kind.startswith("decimal")

    @property
    def is_number(self) -> bool:
        return self.is_decimal or self.kind == "double" or self.kind in WHOLE_NUMBERS

    @property
    def is_id(self) -> bool:
        """It names one thing, so a total or a split of it says nothing."""
        return self.names_a_row or f"_{self.name}".endswith("_id")

    @property
    def is_money(self) -> bool:
        return self.is_decimal and not OTHER_UNITS.search(self.name)


@dataclass(frozen=True)
class Join:
    """The way to one row of another table: `by` is its key, and a column of `before`."""

    before: Clean
    by: str


@dataclass(frozen=True, eq=False)
class Clean:
    """A clean table that can be read, and how the query reaches it."""

    id: str
    path: str
    name: str
    """In the query."""
    columns: dict[str, Column]
    join: Join | None = None


class Source:
    """The first table, and the others that add at most one row to each of its rows.

    The same walk as `lookups` in portal/src/lib/engine.ts, so that the preview and the table agree. A table
    whose key has more than one column is never joined: one of them alone finds many rows.
    """

    def __init__(self, base: str, tables: Sequence[Json]) -> None:
        clean = {table["id"]: table for table in tables if _is_clean(table)}
        if base not in clean:
            raise RequestError("Choose a clean table that a pipeline makes and somebody described.")
        # The first table of a key wins, as on the page.
        by_key = {key: table for table in reversed(clean.values()) if (key := _key(table))}
        names = _names(clean.values())
        self.base = _clean(clean[base], names)
        self.reached = {base: self.base}
        for table in self._walk():
            for column in table.columns.values():
                other = by_key.get(column.name)
                if other and not column.key and other["id"] not in self.reached:
                    self.reached[other["id"]] = _clean(other, names, Join(table, column.name))

    def _walk(self) -> Iterator[Clean]:
        """The nearest first. The list grows while it is read."""
        position = 0
        while position < len(self.reached):
            yield list(self.reached.values())[position]
            position += 1

    def column(self, reference: str) -> Column:
        """`<id of a table>.<column>`, as the page writes it."""
        table, _, name = reference.partition(".")
        found = self.reached[table].columns.get(name) if table in self.reached else None
        if found is None or name.startswith("_"):
            raise RequestError(
                f"{as_written(reference)} cannot be used with {self.base.name}: "
                "it is not there, or no key leads to it."
            )
        if found.personal:
            raise RequestError(f"{name} says something about a person. A gold table is for everybody.")
        return found

    def currency(self) -> str | None:
        """Where the currency of the amounts of the first table is: in itself, or in the nearest table."""
        return next(
            (f"{table.id}.{CURRENCY}" for table in self.reached.values() if CURRENCY in table.columns), None
        )

    def needed(self, columns: Sequence[Column]) -> list[Clean]:
        """The tables that the query reads, each after the one that leads to it."""
        wanted = {self.base.id}
        for column in columns:
            table: Clean | None = self.reached[column.table]
            while table:
                wanted.add(table.id)
                table = table.join.before if table.join else None
        return [table for table in self.reached.values() if table.id in wanted]


def as_written(text: str) -> str:
    """The words of a person as they are: no formatting, no link, and nobody gets a message."""
    return f"`{' '.join(text.replace('`', chr(39)).split())}`"


def _is_clean(table: Json) -> bool:
    """Not a live table: its files also hold changed and deleted rows, and a gold job refuses them."""
    in_lake = re.fullmatch(r"silver/\w+/\w+", table.get("path") or "")
    return bool(in_lake and table.get("format") == "parquet" and table.get("described"))


def _key(table: Json) -> str | None:
    """The column that finds one row of the table. None when it takes more than one."""
    keys = [column["name"] for column in table["columns"] if column.get("key")]
    return keys[0] if len(keys) == 1 else None


def _names(tables: Iterable[Json]) -> dict[str, str]:
    """The name of each table in a query: with its domain when two domains use the same."""
    paths = {table["id"]: table["path"].split("/") for table in tables}
    names = [path[2] for path in paths.values()]
    return {
        found: path[2] if names.count(path[2]) == 1 else f"{path[1]}_{path[2]}"
        for found, path in paths.items()
    }


def _clean(table: Json, names: dict[str, str], join: Join | None = None) -> Clean:
    name, key = names[table["id"]], _key(table)
    columns = {
        column["name"]: Column(
            table=table["id"],
            source=name,
            name=column["name"],
            kind=column["stored"],
            meaning=column["meaning"],
            key=bool(column.get("key")),
            names_a_row=column["name"] == key,
            personal=bool(column.get("personal")),
        )
        for column in table["columns"]
    }
    return Clean(id=table["id"], path=table["path"], name=name, columns=columns, join=join)
