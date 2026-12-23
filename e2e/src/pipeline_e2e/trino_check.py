"""Read gold and the clean tables with SQL, through Trino, and compare them with the source rows.

The files were compared already (lake_check.py). What this adds is what is between the files and a
person who asks: the registered tables, their types, Trino's access to the lake, and its sums.
"""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Any, Protocol

import trino.dbapi
import yaml

from pipeline_e2e.columns import DEFINITIONS
from pipeline_e2e.datasets import DATASETS, Dataset, key_differences
from pipeline_e2e.gold_check import GOLD_TABLES, Key, Row, RowSource, compare_gold, daily_sales
from pipeline_e2e.lake_check import SourceDatabases

SCHEMA, CLEAN = "gold_commerce", "silver_commerce"
TOTALS = f"SELECT currency, sum(orders), sum(net_amount) FROM {SCHEMA}.daily_sales GROUP BY currency"
Totals = dict[str, tuple[int, Decimal]]


class TrinoGold:
    """The gold tables as a person reads them: any user name works, and it can only read."""

    def __init__(self, port: int) -> None:
        self._connection = trino.dbapi.connect(host="127.0.0.1", port=port, user="e2e", catalog="lake")

    def gold(self, name: str) -> list[Row]:
        cursor = self._connection.cursor()
        cursor.execute(f"SELECT * FROM {SCHEMA}.{name}")
        rows = cursor.fetchall()
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in rows]

    def clean_tables(self) -> set[str]:
        cursor = self._connection.cursor()
        cursor.execute(f"SHOW TABLES FROM {CLEAN}")
        return {name for (name,) in cursor.fetchall()}

    def keys(self, dataset: Dataset) -> list[Any]:
        cursor = self._connection.cursor()
        cursor.execute(f"SELECT {dataset.key} FROM {CLEAN}.{dataset.name}")
        return [key for (key,) in cursor.fetchall()]

    def totals(self) -> Totals:
        cursor = self._connection.cursor()
        cursor.execute(TOTALS)
        return {currency: (orders, amount) for currency, orders, amount in cursor.fetchall()}


def expected_totals(source: RowSource) -> Totals:
    """Orders and net amount of each currency, added up from the source rows."""
    inputs = next(table.sources for table in GOLD_TABLES if table.name == "daily_sales")
    days: dict[Key, dict[str, Any]] = daily_sales({name: source.rows(name) for name in inputs})
    orders: dict[str, int] = defaultdict(int)
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    for (_, currency, _, _), measures in days.items():
        orders[currency] += measures["orders"]
        amounts[currency] += measures["net_amount"]
    return {currency: (orders[currency], amounts[currency]) for currency in orders}


class KeySource(Protocol):
    def keys(self, dataset: Dataset, condition: str) -> list[Any]: ...


class CleanTables(Protocol):
    def clean_tables(self) -> set[str]: ...
    def keys(self, dataset: Dataset) -> list[Any]: ...


def has_personal_columns(dataset: Dataset) -> bool:
    definition: Mapping[str, Any] = yaml.safe_load(
        (DEFINITIONS / "silver/commerce" / f"{dataset.name}.yaml").read_text()
    )
    return any(column.get("personal") for column in definition["columns"])


def compare_clean(source: KeySource, sql: CleanTables) -> Iterator[tuple[str, str | None]]:
    """Every row of a clean table can be read, and a table with personal columns is not there at all."""
    there = sql.clean_tables()
    for dataset in DATASETS:
        if has_personal_columns(dataset):
            yield dataset.name, "has personal columns, and SQL can read it" if dataset.name in there else None
        elif dataset.name not in there:
            yield dataset.name, "is not there"
        else:
            expected = source.keys(dataset, dataset.silver_condition)
            yield dataset.name, key_differences(expected, sql.keys(dataset))


def check_trino() -> bool:
    """Print one line per table, and one for the totals; True when all of them are right."""
    source, gold = SourceDatabases(os.environ), TrinoGold(int(os.environ["TRINO_PORT"]))
    correct = True
    for name, rows, problem in compare_gold(source, gold):
        correct = correct and not problem
        print(f"trino/{name}: {problem or f'ok, {rows} rows'}")
    for name, problem in compare_clean(source, gold):
        correct = correct and not problem
        print(f"trino/silver/{name}: {problem or 'ok'}")
    expected, found = expected_totals(source), gold.totals()
    if expected != found:
        print(f"trino/totals: expected {expected}, found {found}")
        return False
    print(f"trino/totals: ok, {found}")
    return correct
