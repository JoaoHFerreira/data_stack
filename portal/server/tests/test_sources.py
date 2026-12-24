"""The source databases, with a copy of their answers."""

from __future__ import annotations

import time

import psycopg
import pymysql
import pytest

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections import oltp as module
from portal_server.connections.oltp import connect, sounds_personal
from portal_server.connectors import CONNECT_SECONDS, QUERY_SECONDS, mysql, postgres

SETTINGS = {
    "PORTAL_SOURCES": "postgres://names@pg.example/shop, mysql://names@my.example:3307/warehouse",
    "PORTAL_SOURCES_PASSWORD": "for-all",
    "PORTAL_SOURCES_WAREHOUSE_PASSWORD": "its-own",
}
SHOP = [
    ("crm.customers", "People who bought", "id", "bigint", None, True),
    ("crm.customers", "People who bought", "email", "text", "To sign in", False),
    ("public.debezium_signal", None, "id", "character varying(42)", None, True),
    ("sales.orders", None, "order_id", "bigint", None, True),
    ("sales.orders", None, "placed_at", "timestamp with time zone", None, False),
    ("sales.orders", None, "tags", "integer[]", None, False),
]
STOCK = [
    ("suppliers", "", "item_id", "int unsigned", "", 1),
    ("suppliers", "", "weight", "decimal(10,3)", "in kg", 0),
    ("suppliers", "", "active", "tinyint(1)", "", 0),
]


@pytest.fixture
def answers(monkeypatch):
    """What each database answers. A test can change it."""
    found = {"shop": SHOP, "warehouse": STOCK}

    def rows(database):
        answer = found[database.address.database]
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer

    monkeypatch.setattr(postgres.Postgres, "_rows", rows)
    monkeypatch.setattr(mysql.Mysql, "_rows", rows)
    return found


@pytest.fixture
def read(repository, answers):
    return lambda: add_connections(read_catalog(repository), [connect(SETTINGS)])


def by_id(tables):
    return {table["id"]: table for table in tables}


def test_a_known_table_gets_its_columns(read):
    result = read()
    assert (answered(result), away(result)) == (["files", "oltp"], {})
    orders = by_id(result["tables"])["source-shop-sales-orders"]
    assert [(c["name"], c["type"], c["stored"]) for c in orders["columns"]] == [
        ("order_id", "number", "bigint"),
        ("placed_at", "date", "timestamp with time zone"),
        ("tags", "text", "integer[]"),
    ]
    assert [c["name"] for c in orders["columns"] if c.get("key")] == ["order_id"]
    assert "notBroughtIn" not in orders


def test_the_words_of_the_database_are_used(read):
    customers = by_id(read()["tables"])["source-shop-crm-customers"]
    assert customers["meaning"] == "People who bought"
    email = customers["columns"][1]
    assert (email["meaning"], email["soundsPersonal"]) == ("To sign in", True)
    assert "personal" not in email, "only a person decides that"


def test_a_table_that_nobody_brought_in_is_offered(read):
    result = read()
    assert list(by_id(result["sourceTables"])) == ["source-warehouse-suppliers"], "and none of the platform"
    suppliers = result["sourceTables"][0]
    assert (suppliers["layer"], suppliers["system"], suppliers["notBroughtIn"]) == (
        "source",
        "MySQL, database warehouse",
        True,
    )
    assert [c["type"] for c in suppliers["columns"]] == ["number", "number", "text"]
    assert result["databases"] == [
        {"system": "PostgreSQL, database shop"},
        {"system": "MySQL, database warehouse"},
    ]


def test_one_database_away_does_not_hide_the_other(read, answers, caplog):
    answers["warehouse"] = pymysql.OperationalError(1045, "Access denied for user 'names'")
    result = read()
    assert answered(result) == ["files", "oltp"]
    assert by_id(result["tables"])["source-shop-sales-orders"]["columns"]
    shop, warehouse = result["databases"]
    assert "away" not in shop
    assert warehouse["away"] == "The database warehouse does not answer, or does not let the portal in."
    assert "Access denied" in caplog.text
    assert not any(password in caplog.text for password in ("for-all", "its-own"))


def test_a_slow_database_does_not_hide_the_other(read, answers, monkeypatch):
    monkeypatch.setattr(module, "WAIT_SECONDS", 0.2)
    answers["shop"] = lambda: time.sleep(1) or SHOP
    result = read()
    assert result["databases"][0]["away"] == "The database shop does not answer in time."
    assert by_id(result["sourceTables"])["source-warehouse-suppliers"]


def test_without_any_database_the_part_is_away(read, answers):
    answers["shop"] = psycopg.OperationalError('connection to server at "pg.example" failed')
    answers["warehouse"] = []
    result = read()
    assert answered(result) == ["files"]
    assert away(result)["oltp"] == (
        "The database shop does not answer, or does not let the portal in. "
        "The database warehouse shows no table to the portal."
    )
    assert "databases" not in result


def test_it_waits_less_than_the_page_does():
    assert max(module.WAIT_SECONDS, CONNECT_SECONDS + QUERY_SECONDS) < 10


@pytest.mark.parametrize(
    "word", ["reltuples", "table_rows", "size", "default", "statistic", "pg_attrdef", "*"]
)
def test_it_never_asks_for_rows_sizes_or_default_values(word):
    questions = postgres.QUESTION + mysql.QUESTION.replace("/*+", "").replace("*/", "")
    assert word not in questions.lower()


# ------------------------------------------------------------------ settings
def test_without_an_address_there_is_no_connection():
    assert connect({"PORTAL_SOURCES_PASSWORD": "x"}) is None
    assert connect({"PORTAL_SOURCES": " "}) is None


def test_each_database_has_its_address_and_password():
    shop, warehouse = connect(SETTINGS).databases
    assert (shop.title, warehouse.title) == ("PostgreSQL", "MySQL")
    assert (shop.address.host, shop.address.port, shop.address.database, shop.address.user) == (
        *("pg.example", None, "shop", "names"),
    )
    assert warehouse.address.port == 3307
    assert (shop.address.password, warehouse.address.password) == ("for-all", "its-own")
    assert "for-all" not in repr(shop.address)


@pytest.mark.parametrize(
    ("address", "problem"),
    [
        ("pg.example/shop", "write each database as"),
        ("oracle://names@pg.example/shop", "write each database as"),
        ("postgres://pg.example/shop", "write each database as"),
        ("postgres://names@pg.example", "write each database as"),
        ("postgres://names:hunter2@pg.example/shop", "no password in an address"),
        ("postgres://names@pg.example/shop?sslmode=disable", "the only option"),
    ],
)
def test_a_wrong_address_is_explained_without_repeating_it(address, problem):
    with pytest.raises(ValueError, match=problem) as error:
        connect({"PORTAL_SOURCES": address, "PORTAL_SOURCES_PASSWORD": "x"})
    assert "hunter2" not in str(error.value)


def test_a_missing_password_is_named():
    with pytest.raises(ValueError, match="PORTAL_SOURCES_SHOP_PASSWORD or PORTAL_SOURCES_PASSWORD"):
        connect({"PORTAL_SOURCES": "postgres://names@pg.example/shop"})


# ------------------------------------------------------------------ personal
@pytest.mark.parametrize(
    "name",
    [
        "email",
        "contact_email",
        "firstName",
        "LAST_NAME",
        "tax_id",
        "ship_to_city",
        "customer_id",
        "card_last4",
        "description",  # free text: a carrier can name a person in it
    ],
)
def test_names_that_sound_personal(name):
    assert sounds_personal(name)


@pytest.mark.parametrize("name", ["name", "product_name", "status", "shipped_at", "zipped"])
def test_names_that_do_not(name):
    assert not sounds_personal(name)


def test_a_database_that_shows_nothing_says_so(read, answers):
    answers["shop"] = []
    assert read()["databases"][0]["away"] == "The database shop shows no table to the portal."
