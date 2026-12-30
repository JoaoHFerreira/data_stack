"""The APIs of a catalog, from the files of analytics/apis."""

from __future__ import annotations

from datetime import date

import pytest

from portal_server import apis
from portal_server.catalog import read_catalog
from test_numbers import NUMBER, write

GOLD = "gold-shop-orders-per-town"
FILE = "analytics/apis/shop/orders.yaml"
API = """
title: Orders
description: Orders per town.
owner: sales-team
table: gold/shop/orders_per_town
versions:
  - {version: 1, numbers: [orders], split_by: [town], old_since: 2026-07-01, last_day: 2026-09-30}
  - {version: 2, numbers: [orders], split_by: [town]}
"""
DEFINITION = """
description: Orders per town
owner: sales-team
keys: [town]
columns:
  - {name: town, type: varchar, description: Where it goes}
  - {name: orders, type: bigint, description: How many}
"""


@pytest.fixture
def shop(repository, monkeypatch):
    monkeypatch.setattr(apis, "_today", lambda: date(2026, 9, 30))
    write(repository, NUMBER)
    gold = repository / "analytics/tables/gold/shop"
    gold.mkdir(parents=True, exist_ok=True)
    (gold / "orders_per_town.yaml").write_text(DEFINITION)
    put(repository, API)
    return repository


def put(repository, text, file=FILE):
    path = repository / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def read(repository):
    catalog = read_catalog(repository)
    return catalog["apis"], catalog["problems"]


def test_an_api_has_what_a_person_needs_to_ask_it(shop, monkeypatch):
    (api,), problems = read(shop)
    number = {"name": "orders", "title": "Orders", "meaning": "How many orders there are.", "unit": "count"}
    old = {"oldSince": "2026-07-01", "lastDay": "2026-09-30"}
    assert problems == []
    assert api == {
        "id": "api-shop-orders",
        "name": "shop/orders",
        "file": FILE,
        "title": "Orders",
        "meaning": "Orders per town.",
        "owner": "sales-team",
        "table": GOLD,
        "path": "gold/shop/orders_per_town",
        "versions": [
            {"version": 2, "numbers": [number], "splitBy": ["town"], "ended": False},
            {"version": 1, "numbers": [number], "splitBy": ["town"], "ended": False, **old},
        ],
        "columns": ["town", "orders"],
        "example": "/data/shop/orders/v2?numbers=orders",
    }
    monkeypatch.setattr(apis, "_today", lambda: date(2026, 10, 1))
    assert [version["ended"] for version in read(shop)[0][0]["versions"]] == [False, True]


def test_it_says_when_it_is_stopped_and_when_it_has_ended(shop, monkeypatch):
    whole = API.replace("  - {version: 2, numbers: [orders], split_by: [town]}\n", "")
    put(shop, f"{whole}instead: shop/other\nstopped: Wrong numbers.\n")
    ((api,), _) = read(shop)
    assert (api["stopped"], api["instead"]) == ("Wrong numbers.", "shop/other")
    monkeypatch.setattr(apis, "_today", lambda: date(2026, 10, 1))
    # Its table may be gone by then, and nothing is wrong with that.
    put(shop, f"{whole}instead: shop/other\nstopped: Wrong numbers.\n".replace("per_town\n", "gone\n"))
    ((api,), problems) = read(shop)
    assert problems == []
    assert not {"stopped", "example", "columnsUnknown"} & set(api)
    assert (api["instead"], api["columns"]) == ("shop/other", [])
    assert api["versions"][0]["numbers"] == [{"name": "orders", "title": "orders"}]


@pytest.mark.parametrize(
    ("text", "file", "problem"),
    [
        (API.replace("title: Orders", ""), FILE, f"{FILE}: title: Field required"),
        (API.replace("gold/shop/", ""), FILE, f"{FILE}: table is not written as gold/<domain>/<table>"),
        (API, "analytics/apis/shop/Orders.yaml", "analytics/apis/shop/Orders.yaml: an API is"),
        (API, "analytics/apis/orders.yaml", "analytics/apis/orders.yaml: an API is"),
    ],
)
def test_a_file_that_cannot_be_read_is_named_and_the_others_stay(shop, text, file, problem):
    put(shop, API, "analytics/apis/shop/second.yaml")
    put(shop, API)
    put(shop, text, file)
    found, (why,) = read(shop)
    assert why.startswith(problem)
    assert "shop/second" in [api["name"] for api in found]


def test_it_says_when_nobody_can_tell_which_columns_it_needs(shop):
    put(shop, API.replace("numbers: [orders]", "numbers: [orders, gone]"))
    ((api,), _) = read(shop)
    assert (api["columns"], api["columnsUnknown"]) == (["town", "orders"], True)
