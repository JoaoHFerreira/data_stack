"""The numbers of a table, from the files of analytics/metrics."""

from __future__ import annotations

from pathlib import Path

import pytest

from portal_server.catalog import read_catalog

REPOSITORY = Path(__file__).resolve().parents[3]
GOLD = "gold-shop-orders-per-town"
NUMBER = """
title: Orders
description: How many orders there are.
owner: sales-team
table: gold/shop/orders_per_town
formula: sum(orders)
unit: count
split_by: [town]
rule: docs/business-rules.md#1-a-cancelled-order-is-not-a-sale
"""


def write(repository: Path, text: str, name: str = "orders.yaml") -> None:
    folder = repository / "analytics/metrics/shop"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def read(repository: Path):
    catalog = read_catalog(repository)
    return {table["id"]: table for table in catalog["tables"]}, catalog["problems"]


def test_a_table_has_its_numbers_with_the_text_of_the_rule(repository):
    write(repository, NUMBER)
    tables, problems = read(repository)
    assert problems == []
    assert tables[GOLD]["numbers"] == [
        {
            "name": "orders",
            "file": "analytics/metrics/shop/orders.yaml",
            "title": "Orders",
            "meaning": "How many orders there are.",
            "unit": "count",
            "owner": "sales-team",
            "splitBy": ["town"],
            "rule": {
                "title": "1. A cancelled order is not a sale",
                "text": ["It is in no measure, only in cancelled_orders."],
                "file": "docs/business-rules.md",
            },
        }
    ]
    assert [name for name, table in tables.items() if {"numbers", "numbersUnread"} & set(table)] == [GOLD]


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("title: Orders", "title: [", "orders.yaml"),
        (NUMBER, "just a text", "orders.yaml"),
        (NUMBER, "", "orders.yaml"),
        ("owner: sales-team", "", "orders.yaml: owner is missing"),
        ("owner: sales-team", "owner: [a]", "orders.yaml: owner is missing, or is not a text"),
        ("[town]", "town", "split_by is not a list of columns"),
        ("gold/shop/orders_per_town", "orders_per_town", "table is not written as gold/<domain>/<table>"),
        ("gold/shop/orders_per_town", "gold/shop/gone", "no pipeline writes its table"),
        ("#1-a", "#2-a", "docs/business-rules.md has no heading 2-a-cancelled-order-is-not-a-sale"),
        ("docs/business-rules.md", "docs/../../secret.md", "rule is not a link to a heading"),
        ("docs/business-rules.md", "/etc/passwd", "rule is not a link to a heading"),
    ],
)
def test_a_broken_file_is_named_and_the_page_and_the_other_numbers_stay(repository, old, new, problem):
    assert old in NUMBER
    write(repository, NUMBER.replace(old, new))
    write(repository, NUMBER.replace("title: Orders", "title: All orders"), "total.yaml")
    tables, problems = read(repository)
    assert len(problems) == 1
    assert problem in problems[0]
    assert [number["name"] for number in tables[GOLD]["numbers"]] == ["total"]
    assert [name for name, table in tables.items() if table.get("numbersUnread")] == [GOLD]


def test_a_page_of_rules_that_cannot_be_read_is_named_too(repository):
    write(repository, NUMBER)
    page = repository / "docs/business-rules.md"
    page.write_bytes(page.read_bytes() + b"\xff")
    tables, problems = read(repository)
    assert problems == [
        "analytics/metrics/shop/orders.yaml: docs/business-rules.md cannot be read (UnicodeDecodeError)",
        "docs/business-rules.md: cannot be read (UnicodeDecodeError)",
    ]
    assert tables[GOLD]["numbersUnread"]


def test_this_repository_shows_the_share_on_time_at_its_table():
    tables, problems = read(REPOSITORY)
    assert problems == []
    (number,) = tables["gold-commerce-delivery-performance"]["numbers"]
    assert (number["title"], number["unit"], number["owner"]) == ("Share on time", "share", "data-team")
    assert "on_time / (on_time + late)" in " ".join(number["rule"]["text"])
