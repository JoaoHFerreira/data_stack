"""The first rows of a table that nobody asked for yet: the query, and what is never read."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from portal_server.app import create_app
from portal_server.catalog import read_catalog
from portal_server.connections.query_engine import QueryEngine
from portal_server.requests import Recipe, RequestError
from portal_server.try_gold import MOST_TRIED, trial

ROOT = Path(__file__).parents[3]
IDS = "silver-commerce-"
COUNT = {"operation": "count"}


def recipe(base, measures=(COUNT,), groups=(), filters=()):
    return {
        "base": IDS + base,
        "measures": [
            {**item, **({"column": IDS + item["column"]} if "column" in item else {})} for item in measures
        ],
        "groups": [{"column": IDS + column, "by": by} for column, by in groups],
        "filters": [{"column": IDS + column, "is": sign, "value": value} for column, sign, value in filters],
    }


def tried(tables, *choice):
    return trial(Recipe.model_validate(recipe(*choice)), tables)


@pytest.fixture(scope="module")
def tables():
    return read_catalog(ROOT)["tables"]


def test_the_query_of_the_job_with_the_names_of_the_engine(tables):
    cost = {"operation": "sum", "column": "shipments.shipping_cost"}
    splits = [("shipments.shipped_at", "month"), ("shipments.currency", None), ("warehouses.name", None)]
    found = tried(tables, "shipments", [cost], splits, [("shipments.carrier", "is", "partner's")])
    assert (
        found.sql.split()
        == (
            "SELECT CAST(DATE_TRUNC('MONTH', CAST(shipments.shipped_at AS DATE)) AS DATE) "
            "AS shipped_at_month, "
            "COALESCE(shipments.currency, '(empty)') AS currency, "
            "COALESCE(warehouses.name, '(empty)') AS name, "
            "CAST(SUM(shipments.shipping_cost) AS DECIMAL(18, 2)) AS total_shipping_cost "
            'FROM "lake"."silver_commerce"."shipments" AS shipments '
            'LEFT JOIN "lake"."silver_commerce"."warehouses" AS warehouses '
            "ON warehouses.warehouse_id = shipments.warehouse_id "
            "WHERE NOT shipments.shipped_at IS NULL AND shipments.carrier = 'partner''s' "
            f"GROUP BY 1, 2, 3 ORDER BY 1 DESC, 2 ASC, 3 ASC LIMIT {MOST_TRIED + 1}"
        ).split()
    )
    assert [(column.name, column.kind) for column in found.columns] == [
        ("shipped_at_month", "date"),
        ("currency", "varchar"),
        ("name", "varchar"),
        ("total_shipping_cost", "decimal(18,2)"),
    ]


@pytest.mark.parametrize(
    "choice",
    [
        ("orders", [COUNT], [("orders.channel", None)]),
        # Only the currency, which is not personal, is in the table with personal columns.
        (
            "order-items",
            [{"operation": "sum", "column": "order-items.line_total"}],
            [("orders.currency", None)],
        ),
        ("order-items", [COUNT], [("products.name", None)], [("orders.status", "is", "delivered")]),
    ],
)
def test_a_table_with_a_personal_column_is_not_read_at_all(tables, choice):
    with pytest.raises(RequestError, match=r"silver/commerce/orders, with personal data.*still ask"):
        tried(tables, *choice)


def test_a_live_table_is_not_read_also_without_a_personal_column(tables):
    live = next(table for table in tables if table["id"] == "silver-sales-order-items")
    assert live["described"] and not any(column.get("personal") for column in live["columns"])
    choice = {"base": live["id"], "measures": [COUNT], "groups": [{"column": f"{live['id']}.sku"}]}
    with pytest.raises(RequestError, match="Choose a clean table"):
        trial(Recipe.model_validate({**choice, "filters": []}), tables)


def test_a_table_on_the_way_counts_too(tables):
    """Products leads to categories: with a personal column in products, neither can be read."""
    choice = ("order-items", [COUNT], [("categories.name", None)])
    assert "categories" in tried(tables, *choice).sql
    marked = copy.deepcopy(tables)
    products = next(table for table in marked if table["id"] == IDS + "products")
    products["columns"][0]["personal"] = True
    with pytest.raises(RequestError, match="silver/commerce/products, with personal data"):
        tried(marked, *choice)


class Engine:
    """Answers each query with the rows that a test gives it."""

    title = "A query engine"

    def __init__(self, rows):
        self.asked, self._rows = [], rows

    def start(self, sql):
        self.asked.append(sql)
        rows = self._rows

        class Query:
            is_running = False

            def __init__(self):
                self.sql, self.rows = sql, rows

            def advance(self):
                raise AssertionError("it has ended")

            def cancel(self):
                pass

        return Query()


def send(engine, body):
    app = create_app(ROOT, ROOT / "page", ["localhost"], [QueryEngine(engine, ROOT)])
    return TestClient(app, base_url="http://localhost").post("/api/query_engine/try", json=body)


def test_the_answer_has_the_columns_and_says_that_there_are_more():
    engine = Engine([[f"p{number}", number] for number in range(MOST_TRIED + 1)])
    answer = send(engine, recipe("order-items", [COUNT], [("products.name", None)])).json()
    assert [column["name"] for column in answer["columns"]] == ["name", "number_of_order_items"]
    assert all(column["meaning"] and column["stored"] for column in answer["columns"])
    assert (len(answer["rows"]), answer["more"], answer["sql"]) == (MOST_TRIED, True, engine.asked[0])


@pytest.mark.parametrize(
    ("body", "status", "text"),
    [
        (recipe("orders", [COUNT], [("orders.channel", None)]), 422, "personal data"),
        (recipe("refunds"), 422, "at least one split"),
        ({**recipe("refunds"), "sql": "SELECT 1"}, 422, "sql"),
    ],
)
def test_what_is_refused_is_never_asked(body, status, text):
    engine = Engine([])
    answer = send(engine, body)
    assert (answer.status_code, engine.asked) == (status, [])
    assert text in answer.text
