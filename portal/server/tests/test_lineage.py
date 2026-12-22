"""The lineage connection on the small copy of the repository."""

from __future__ import annotations

import pytest
from stack_lineage.model import Transformation

from portal_server.catalog import read_catalog
from portal_server.connections import AwayError, add_connections
from portal_server.connections.known import connections
from portal_server.connections.lineage import Lineage, _how, connect


@pytest.fixture(autouse=True)
def complete_jobs(repository):
    """The jobs of the small copy, with what the tool needs from a job: the version and the host."""
    path = repository / PIPELINE
    text = path.read_text().replace('{"source": {', '{"version": 1, "source": {')
    text = text.replace('{"inputs": {', '{"version": 1, "inputs": {')
    text = text.replace('"database": "shop",', '"database": "shop", "host": "db",')
    path.write_text(text)


def catalog(root):
    return add_connections(read_catalog(root), [connect({}, root)])


PIPELINE = "airflow/dags/domains/shop/daily.yaml"


def table(content, table_id):
    return next(table for table in content["tables"] if table["id"] == table_id)


def columns(content, table_id):
    return {column["name"]: column for column in table(content, table_id)["columns"]}


def test_it_is_on_without_settings(repository):
    assert [found.name for found in connections({}, repository)] == ["lineage"]


def test_a_column_is_followed_back_to_the_system(repository):
    content = catalog(repository)
    assert (content["connected"], content["away"]) == (["files", "lineage"], {})
    town = columns(content, "silver-shop-orders")["town"]
    assert (town["from"], town["how"]) == (["bronze-shop-orders.town"], "unchanged")
    # What the job reads is in bronze, and a copy of personal data is personal.
    raw = columns(content, "bronze-shop-orders")["town"]
    assert (raw["from"], raw["personal"]) == (["source-shop-crm-customers.city"], True)
    assert columns(content, "source-shop-crm-customers")["city"]["seenByLineage"]


def test_unknown_keeps_its_reason_and_has_no_way_back(repository):
    path = repository / "analytics/tables/silver/shop/orders.yaml"
    path.write_text(path.read_text() + "  - {name: status, type: varchar, description: Where it is}\n")
    status = columns(catalog(repository), "silver-shop-orders")["status"]
    assert status["from"] == []
    assert status["unknown"] == "the job that writes it gives no column with this name"


def test_the_columns_that_decide_the_rows(repository):
    silver = table(catalog(repository), "silver-shop-orders")
    deciders = {(found["column"], found["why"]) for found in silver["rowDeciders"]}
    column = "bronze-shop-orders.order_id"
    assert (column, "a row that breaks the check not_null:order_id is set aside") in deciders
    assert (column, "rows with the same value are kept once") in deciders


def test_a_table_the_tool_does_not_follow_says_so(repository):
    content = catalog(repository)
    found = table(content, "silver-live-orders")
    assert found["lineage"] == "the lineage tool does not follow this table"
    assert "rowDeciders" not in found
    assert all(not column["from"] for column in found["columns"])


def test_a_gold_table_is_followed(repository):
    content = catalog(repository)
    gold = table(content, "gold-shop-orders-per-town")
    assert "lineage" not in gold
    town = columns(content, "gold-shop-orders-per-town")["town"]
    assert (town["from"], town["how"]) == (["silver-shop-orders.town"], "unchanged")
    assert columns(content, "gold-shop-orders-per-town")["orders"]["generated"]  # count(*)
    assert gold["rowDeciders"] == [
        {"column": "silver-shop-orders.town", "why": "there is one row for each of its values"}
    ]


def test_a_job_that_cannot_be_read_is_named(repository):
    path = repository / PIPELINE
    path.write_text(path.read_text().replace('"keys": ["order_id"]', '"keys": ["{{ ds }}"]'))
    silver = table(catalog(repository), "silver-shop-orders")
    assert "silver_orders: the job has a template that only Airflow can fill" in silver["lineage"]


def test_away_when_no_pipeline_can_be_read(repository):
    (repository / PIPELINE).write_text("{ not yaml")
    with pytest.raises(AwayError) as error:
        Lineage(repository).read([])
    assert str(repository) not in str(error.value)


@pytest.mark.parametrize(
    ("subtype", "description", "words"),
    [
        ("IDENTITY", "", "unchanged"),
        ("TRANSFORMATION", "trim, empty_to_null", "spaces at the ends removed, empty text becomes no value"),
        (
            "TRANSFORMATION",
            "cast to decimal(12,2), empty_to_null if it is a string, its type is not known",
            "changed to the type decimal(12,2), if it is text: empty text becomes no value",
        ),
        (
            None,
            "trim if it is a string, its type is not known",
            "maybe changed: if it is text: spaces at the ends removed",
        ),
        ("AGGREGATION", "", "calculated over many rows"),
        ("SOMETHING_NEW", "", "something new"),
    ],
)
def test_how_a_value_was_changed_in_words(subtype, description, words):
    assert _how(Transformation("DIRECT", subtype, description)) == words
