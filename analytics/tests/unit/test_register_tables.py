"""The registration without Trino: what is sent for which catalog, and what is refused."""

import json

import pytest

import check_columns
import register_tables
from lake import ANALYTICS, definition, git_definitions
from register_tables import Catalog, DefinitionError, Trino, TrinoError, main, read_tables

LAKE = {"LAKE_GOLD_URI": "s3://lake/gold", "LAKE_SILVER_URI": "s3://lake/silver"}
SALES = {"gold/shop/sales": definition({"day": "date", "amount": "decimal(18,2)", "_at": "timestamp"})}
CREATE_SALES = """CREATE TABLE lake.gold_shop."sales" (
   "day" date COMMENT 'day',
   "amount" decimal(18, 2) COMMENT 'amount',
   "_at" timestamp(3) COMMENT '_at'
)
COMMENT 'A table'
WITH (
   external_location = 's3://lake/gold/shop/sales',
   format = 'PARQUET'
)"""


class FakeTrino:
    """Holds the CREATE statement of each table, by full name, and the statements that changed it."""

    def __init__(self, tables=None, schemas=("gold_shop",)):
        self.tables = dict(tables or {})
        self.schemas = ["information_schema", *schemas]
        self.changes = []

    def query(self, statement):
        if "information_schema.tables" in statement:
            return [name.split(".") for name in self.tables]
        if statement.startswith("SHOW SCHEMAS"):
            return [[schema] for schema in self.schemas]
        if statement.startswith("SHOW CREATE TABLE"):
            return [[self.tables[statement.removeprefix("SHOW CREATE TABLE lake.").replace('"', "")]]]
        self.changes.append(statement.split(" (")[0])
        return []


def test_the_statement_has_the_folder_the_types_and_the_meaning():
    (table,) = read_tables(SALES, LAKE)
    assert (table.full_name, table.create) == ("gold_shop.sales", CREATE_SALES)


def test_text_is_quoted():
    (table,) = read_tables({"gold/shop/sales": definition({"day": "date"}, "The shop's day")}, LAKE)
    assert "COMMENT 'The shop''s day'" in table.create


def test_the_definitions_in_git_are_accepted():
    """There can be more: the data portal proposes tables."""
    ours = {"gold_commerce.daily_sales", "gold_commerce.delivery_performance", "gold_commerce.product_sales"}
    ours |= {"silver_commerce.order_items", "silver_commerce.refunds"}
    names = {table.full_name for table in read_tables(git_definitions(), LAKE)}
    assert ours <= names
    assert not names & {"silver_commerce.orders", "silver_commerce.shipment_events"}, (
        "they have personal columns"
    )


def test_one_table_with_a_personal_column_stops_the_registration():
    """Nothing is registered: whoever made the list did not look at the marks."""
    people = definition({"id": "bigint", "email": "varchar"})
    people["columns"][1]["personal"] = True
    with pytest.raises(DefinitionError, match="silver/shop/people: personal columns .*: email"):
        read_tables({**SALES, "silver/shop/people": people}, LAKE)


def test_one_live_table_stops_the_registration_also_without_a_personal_column():
    """Its files are Delta: read as Parquet they give rows that were changed or deleted."""
    lines = definition({"id": "bigint", "_cdc_op": "varchar"}) | {"live": True}
    with pytest.raises(DefinitionError, match="silver/online/lines: a live table is Delta"):
        read_tables({**SALES, "silver/online/lines": lines}, LAKE)


def test_no_live_table_of_git_is_registered():
    tables = check_columns.read_definitions(ANALYTICS / "tables")
    live = {path for path, table in tables.items() if table.get("live")}
    open_columns = [p for p in live if not any(c.get("personal") for c in tables[p]["columns"])]
    assert open_columns, "without such a table only the personal columns would keep them out"
    assert not live & set(git_definitions())


@pytest.mark.parametrize(
    ("definitions", "environment", "message"),
    [
        ({}, LAKE, "no definitions"),
        (SALES, {}, "LAKE_GOLD_URI is not set"),
        ({"gold/sales": {}}, LAKE, "expected <layer>/<domain>/<table>"),
        ({"gold/shop/sales": definition({"day": "string"})}, LAKE, "type 'string'"),
        ({"gold/shop/sales": definition({"day; DROP": "date"})}, LAKE, "column name"),
        ({"gold/shop/sales": {"columns": []}}, LAKE, "KeyError 'description'"),
        ({"gold/shop/sales": {"description": "", "columns": []}}, LAKE, "no columns"),
        ({"gold/shop/sales": None}, LAKE, "TypeError"),
    ],
)
def test_wrong_definitions_are_refused(definitions, environment, message):
    with pytest.raises(DefinitionError, match=message):
        read_tables(definitions, environment)


@pytest.mark.parametrize(
    ("before", "actions", "changes"),
    [
        ({}, {"gold_shop.sales": "created"}, ["CREATE TABLE lake.gold_shop.sales"]),
        ({"gold_shop.sales": CREATE_SALES.replace('"', "")}, {"gold_shop.sales": "unchanged"}, []),
        (
            {"gold_shop.sales": CREATE_SALES.replace("decimal(18, 2)", "double")},
            {"gold_shop.sales": "replaced"},
            ["DROP TABLE lake.gold_shop.sales", "CREATE TABLE lake.gold_shop.sales"],
        ),
        (
            {"gold_shop.sales": CREATE_SALES, "gold_shop.old": "..."},
            {"gold_shop.sales": "unchanged", "gold_shop.old": "dropped"},
            ["DROP TABLE lake.gold_shop.old"],
        ),
    ],
)
def test_the_catalog_becomes_the_definitions(before, actions, changes):
    trino = FakeTrino(before)
    assert Catalog(trino).make_equal_to(read_tables(SALES, LAKE)) == actions
    sent = [statement.replace('"', "") for statement in trino.changes]
    assert sent == ["CREATE SCHEMA IF NOT EXISTS lake.gold_shop", *changes]


def test_a_schema_without_definitions_goes_after_its_tables():
    trino = FakeTrino({"gold_old.sales": "..."}, schemas=("gold_shop", "gold_old"))
    Catalog(trino).make_equal_to(read_tables(SALES, LAKE))
    assert trino.changes[-2:] == ['DROP TABLE lake.gold_old."sales"', "DROP SCHEMA lake.gold_old"]


def run(monkeypatch, capsys, path, **environment):
    for name in ("TRINO_URL", "LAKE_GOLD_URI"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["register_tables.py", str(path)])
    code = main()
    return code, json.loads(capsys.readouterr().out)


def test_wrong_settings_end_with_2(monkeypatch, capsys, tmp_path):
    file = tmp_path / "tables.json"
    assert run(monkeypatch, capsys, file)[0] == 2
    file.write_text(json.dumps(SALES))
    code, result = run(monkeypatch, capsys, file, **LAKE)
    assert (code, result) == (2, {"status": "invalid", "error": "TRINO_URL is not set"})


def test_a_trino_that_never_answers_ends_with_1(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(register_tables, "START_TIMEOUT_SECONDS", -1)
    file = tmp_path / "tables.json"
    file.write_text(json.dumps(SALES))
    code, result = run(monkeypatch, capsys, file, TRINO_URL="http://127.0.0.1:9", **LAKE)
    assert (code, result["status"]) == (1, "error")
    with pytest.raises(TrinoError, match="Connection refused"):
        Trino("http://127.0.0.1:9").query("SELECT 1")
