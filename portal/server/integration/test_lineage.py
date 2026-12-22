"""The real tool on the real pipelines of this repository: no container, stack-lineage is a library."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.lineage import PLAIN, connect

REPOSITORY = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def content():
    return add_connections(read_catalog(REPOSITORY), [connect({}, REPOSITORY)])


def columns(content, table_id):
    table = next(table for table in content["tables"] if table["id"] == table_id)
    return {column["name"]: column for column in table["columns"]}


def test_a_column_of_silver_orders_goes_back_to_the_shop(content):
    assert (content["connected"], content["away"]) == (["files", "lineage"], {})
    total = columns(content, "silver-commerce-orders")["grand_total"]
    assert total["from"] == ["bronze-commerce-orders.grand_total"]
    assert total["how"].startswith("changed to the type decimal(12,2)")
    raw = columns(content, "bronze-commerce-orders")["grand_total"]
    assert (raw["from"], raw["how"]) == (["source-commerce-sales-orders.grand_total"], "unchanged")


def test_a_column_of_gold_goes_back_to_the_clean_tables(content):
    units = columns(content, "gold-commerce-product-sales")["units"]
    assert units["from"] == ["silver-commerce-order-items.quantity"]
    assert columns(content, "silver-commerce-order-items")["quantity"]["from"]


def test_every_column_has_a_way_back_or_a_reason(content):
    """Never an empty answer that the page could read as `starts here`."""
    for table in content["tables"]:
        covered = table["layer"] != "source" and not table.get("lineage")
        for column in table["columns"]:
            answered = column["from"] or column.get("unknown") or column.get("generated")
            assert answered or not covered, (table["id"], column["name"])
            for reason in (column.get("unknown", ""), *table.get("rowsUnknown", [])):
                assert not any(technical in reason for technical in PLAIN), reason
                assert "result line" not in reason, reason


def test_it_takes_a_moment():
    tables = read_catalog(REPOSITORY)["tables"]
    start = time.monotonic()
    connect({}, REPOSITORY).read(tables)
    assert time.monotonic() - start < 3
