"""The cards that the metabase chart installs, against what really changes.

One value of silver is changed, the gold queries and the cards run again, and every card whose numbers differ
must be one that `uses` names. DuckDB runs the cards: they use only SQL that it shares with Trino.
`test_trino.py` asks Trino itself.
"""

from __future__ import annotations

from collections import Counter

import duckdb
import pyarrow as pa
import pytest

from stack_lineage.catalog import LineageCatalog
from stack_lineage.dashboards import Card, DashboardReader, Metrics, TableDefinitions
from stack_lineage.sources import PipelineReader
from stack_lineage.usage import Usage, UsageFinder

from .conftest import PIPELINE, ROOT
from .test_gold import GOLD, SHOP, Tables, Values, arrow, changed_tables, differences

INSTALLED = ROOT / "k8s/charts/metabase/files/dashboards"
GOLD_TABLES = ("daily_sales", "product_sales", "delivery_performance")
# Product 9 is not in silver yet, so its card has to show the number instead of the name.
SOLD: Tables = {**SHOP, "order_items": {**SHOP["order_items"], "product_id": [7, 8, 7, 8, 9]}}
Results = dict[str, Values]
connection = duckdb.connect(config={"threads": 1})


@pytest.fixture(scope="module")
def catalog() -> LineageCatalog:
    definitions = TableDefinitions(ROOT / "analytics/tables")
    return LineageCatalog(PipelineReader().read(PIPELINE), lambda dataset, _: definitions.columns(dataset))


@pytest.fixture(scope="module")
def cards(catalog: LineageCatalog) -> list[Card]:
    return DashboardReader(catalog, metrics=Metrics(INSTALLED.with_name("metrics"))).read(INSTALLED)


def gold_of(silver: Tables) -> dict[str, pa.Table] | None:
    """None when a gold job stops, as it does for an order status that it does not know."""
    with connection.cursor() as cursor:
        cursor.execute("SET TimeZone = 'UTC'")
        for name, columns in silver.items():
            table = {k: v if isinstance(v, pa.Array) else arrow(v, v) for k, v in columns.items()}
            cursor.register(name, pa.table(table))
        queries = {name: (GOLD / f"{name}.sql").read_text() for name in GOLD_TABLES}
        try:
            return {name: cursor.sql(query).to_arrow_table() for name, query in queries.items()}
        except duckdb.Error:
            return None


def shown(cards: list[Card], gold: dict[str, pa.Table]) -> Results:
    """What each card shows for one currency: the values of its columns, in any order."""
    results = {}
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA IF NOT EXISTS gold_commerce")
        for name, content in gold.items():
            cursor.register("content", content)
            cursor.execute(f"CREATE OR REPLACE TABLE gold_commerce.{name} AS SELECT * FROM content")
        for card in cards:
            assert card.lineage.query is not None
            query = card.lineage.query.replace("a value chosen in the filter", "BRL")
            answer = cursor.sql(query).to_arrow_table()
            columns = {name: answer[name].to_pylist() for name in answer.schema.names}
            results[card.name] = {name: Counter(map(repr, values)) for name, values in columns.items()}
    return results


def changes(before: Results, after: Results) -> dict[str, set[str]]:
    found = {name: differences(before[name], after[name]) for name in before}
    return {name: columns for name, columns in found.items() if columns}


def used_by(catalog: LineageCatalog, cards: list[Card], table: str, column: str) -> dict[str, Usage]:
    finder = UsageFinder(catalog, cards, catalog.find_dataset(table), column)
    return {card.name: usage for card, usage in finder.cards()}


def assert_named(found: dict[str, set[str]], usage: dict[str, Usage], what: str) -> None:
    for card, columns in found.items():
        assert usage[card].decides_rows or columns <= {*usage[card].values, *usage[card].decided}, (
            f"{what} changes {columns} of {card}"
        )


def test_every_card_that_changes_with_a_silver_column_is_named(
    catalog: LineageCatalog, cards: list[Card]
) -> None:
    gold = gold_of(SOLD)
    assert gold is not None and len(cards) == 8
    before, changed = shown(cards, gold), set()
    for table, column in [(table, column) for table, columns in SOLD.items() for column in columns]:
        usage = used_by(catalog, cards, f"silver.commerce.{table}", column)
        assert not any(item.doubts for item in usage.values())
        for silver in changed_tables(SOLD, table, column):
            if (after := gold_of(silver)) is None:
                continue
            found = changes(before, shown(cards, after))
            assert_named(found, usage, f"{table}.{column}")
            changed |= {*found}
    assert changed == {card.name for card in cards}  # no card is right only because it never changes


def test_the_cards_name_only_gold_columns_that_change_them(
    catalog: LineageCatalog, cards: list[Card]
) -> None:
    gold = gold_of(SOLD)
    assert gold is not None
    tables = {
        name: {c: table[c].combine_chunks() for c in table.schema.names} for name, table in gold.items()
    }
    before, named = shown(cards, gold), 0
    for table, column in [(table, column) for table, columns in tables.items() for column in columns]:
        usage = used_by(catalog, cards, f"gold.commerce.{table}", column)
        found: dict[str, set[str]] = {}
        for values in changed_gold(tables[table][column]):
            after = {**gold, table: pa.table({**tables[table], column: values})}
            for card, names in changes(before, shown(cards, after)).items():
                found.setdefault(card, set()).update(names)
        assert_named(found, usage, f"{table}.{column}")
        for card, item in usage.items():
            assert {*item.values, *item.decided} <= found.get(card, set()), f"{table}.{column} in {card}"
            named += item.is_used
    assert named > len(cards)


def changed_gold(values: pa.Array) -> list[pa.Array]:
    """Other values of the same type: the first one, for each row in turn, and no value."""
    listed = values.to_pylist()
    others = [next((other for other in listed if other not in (None, value)), None) for value in listed]
    new = [[*listed[:i], other, *listed[i + 1 :]] for i in range(len(listed)) for other in (others[i], None)]
    return [pa.array(item, values.type) for item in new]


def test_the_columns_of_a_card_have_the_names_that_the_engine_gives(cards: list[Card]) -> None:
    gold = gold_of(SOLD)
    assert gold is not None
    answers = shown(cards, gold)
    assert {card.name: [*card.output.columns] for card in cards} == {
        name: [*columns] for name, columns in answers.items()
    }
