"""The real tool on the real pipelines of this repository: no container, stack-lineage is a library."""

from __future__ import annotations

import time
from pathlib import Path

import pyarrow as pa
import pytest
from deltalake import write_deltalake

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.known import connections
from portal_server.connections.lineage import PLAIN, connect

REPOSITORY = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def content():
    return add_connections(read_catalog(REPOSITORY), [connect({}, REPOSITORY)])


def columns(content, table_id):
    table = next(table for table in content["tables"] if table["id"] == table_id)
    return {column["name"]: column for column in table["columns"]}


def test_a_column_of_silver_orders_goes_back_to_the_shop(content):
    assert (answered(content), away(content)) == (["files", "lineage"], {})
    total = columns(content, "silver-commerce-orders")["grand_total"]
    assert total["from"] == ["bronze-commerce-orders.grand_total"]
    assert total["how"].startswith("changed to the type decimal(12,2)")
    raw = columns(content, "bronze-commerce-orders")["grand_total"]
    assert (raw["from"], raw["how"]) == (["source-commerce-sales-orders.grand_total"], "unchanged")


def test_a_column_of_gold_goes_back_to_the_clean_tables(content):
    units = columns(content, "gold-commerce-product-sales")["units"]
    assert units["from"] == ["silver-commerce-order-items.quantity"]
    assert columns(content, "silver-commerce-order-items")["quantity"]["from"]


def test_the_definitions_answer_for_every_column_of_gold(content):
    """The query of daily_sales reads `SELECT *`: only the definition says that no column hides behind it."""
    gold = [table["id"] for table in content["tables"] if table["layer"] == "gold"]
    for name, column in ((name, c) for table_id in gold for name, c in columns(content, table_id).items()):
        assert column["from"] or column.get("generated"), name
    gross = columns(content, "gold-commerce-daily-sales")["gross_amount"]["from"]
    assert "silver-commerce-orders.subtotal" in gross
    assert "silver-commerce-orders.status" in gross


def test_a_live_table_is_followed_by_its_definition_without_the_lake(content):
    live = [table for table in content["tables"] if table.get("madeBy", {}).get("engine") == "cdc"]
    assert live
    for table in live:
        assert "columnsUnknown" not in table
        (source,) = table["inputs"]
        for column in table["columns"]:
            own = column["name"].startswith("_")
            assert column["from"] == ([] if own else [f"{source}.{column['name']}"]), table["id"]
            assert bool(column.get("generated")) == own, (table["id"], column["name"])


def test_live_tables_are_followed_to_both_databases(tmp_path):
    """The lake is a folder here. Its tables have the columns that the applier writes."""
    live = {
        "silver/sales/orders": ("order_id", "grand_total", "_cdc_op"),
        "silver/operations/inventory": ("inventory_id", "_cdc_op"),
    }
    for path, names in live.items():
        write_deltalake(tmp_path / path, pa.table({name: pa.array([1]) for name in names}))
    found = connections({"PORTAL_LAKE_URI": str(tmp_path)}, REPOSITORY)
    content = add_connections(read_catalog(REPOSITORY), found)
    assert away(content) == {}
    orders = columns(content, "silver-sales-orders")
    assert (orders["grand_total"]["from"], orders["grand_total"]["how"]) == (
        ["source-commerce-sales-orders.grand_total"],
        "unchanged",
    )
    assert orders["_cdc_op"]["generated"]
    stock = columns(content, "silver-operations-inventory")
    assert stock["inventory_id"]["from"] == ["source-operations-inventory.inventory_id"]


def test_every_column_has_a_way_back_or_a_reason(content):
    """Never an empty answer that the page could read as `starts here`."""
    for table in content["tables"]:
        covered = table["layer"] != "source" and not table.get("lineage")
        for column in table["columns"]:
            answered = column["from"] or column.get("unknown") or column.get("generated")
            assert answered or not covered, (table["id"], column["name"])
            whole_table = [*table.get("rowsUnknown", []), table.get("columnsUnknown", "")]
            for reason in (column.get("unknown", ""), *whole_table):
                assert not any(technical in reason for technical in PLAIN), reason
                assert "result line" not in reason, reason


def test_it_takes_a_moment():
    tables = read_catalog(REPOSITORY)["tables"]
    start = time.monotonic()
    connect({}, REPOSITORY).read(tables)
    assert time.monotonic() - start < 3
