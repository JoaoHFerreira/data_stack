from __future__ import annotations

import pytest

from portal_server.catalog import read_catalog
from portal_server.pipelines import ReadError
from portal_server.words import ACTIONS

PIPELINE = "airflow/dags/domains/shop/daily.yaml"
DEFINITION = "analytics/tables/silver/shop/orders.yaml"


def tables(repository):
    catalog = read_catalog(repository)
    assert catalog["problems"] == []
    return {table["id"]: table for table in catalog["tables"]}


def test_every_table_of_the_pipelines_and_of_cdc_is_there_from_source_to_gold(repository):
    assert list(tables(repository)) == [
        "source-shop-crm-customers",
        "source-shop-sales-orders",
        "source-warehouse-stock",
        "bronze-shop-orders",
        "silver-live-orders",
        "silver-live-stock",
        "silver-shop-orders",
        "gold-shop-orders-per-town",
    ]


def test_a_table_knows_what_it_is_made_from(repository):
    found = tables(repository)
    assert found["bronze-shop-orders"]["inputs"] == ["source-shop-crm-customers", "source-shop-sales-orders"]
    assert found["silver-shop-orders"]["inputs"] == ["bronze-shop-orders"]
    assert found["gold-shop-orders-per-town"]["inputs"] == ["silver-shop-orders"]
    assert found["silver-live-orders"]["inputs"] == ["source-shop-sales-orders"]


def test_meaning_owner_and_personal_columns_come_from_the_definition(repository):
    table = tables(repository)["silver-shop-orders"]
    assert (table["meaning"], table["owner"], table["described"]) == ("One row per order", "sales-team", True)
    order, town = table["columns"]
    assert order["key"] and not order.get("personal")
    assert town["personal"] and town["stored"] == "varchar"


def test_a_table_without_definition_says_so_and_shows_only_the_columns_its_query_names(repository):
    table = tables(repository)["bronze-shop-orders"]
    assert (table["described"], table["owner"]) == (False, "data-team")
    assert [column["name"] for column in table["columns"]] == ["order_id", "town"]


def test_how_a_table_is_made(repository):
    found = tables(repository)
    assert found["silver-shop-orders"]["checks"] == [
        {"text": "order_id: never empty", "action": "If not, the row is set aside"}
    ]
    assert found["gold-shop-orders-per-town"]["checks"] == [
        {"text": "town: never empty", "action": ACTIONS["fail"]},
        {"text": "town: never twice", "action": ACTIONS["fail"]},
    ]
    assert found["gold-shop-orders-per-town"]["sql"].startswith('SELECT town, count(*) AS "orders"')
    assert found["gold-shop-orders-per-town"]["madeBy"] == {
        "kind": "orchestrator",
        "pipeline": "shop__daily",
        "engine": "duckdb",
        "file": PIPELINE,
        "task": "gold_orders_per_town",
    }
    assert found["gold-shop-orders-per-town"]["schedule"] == "Every day at 02:17 UTC"
    assert found["silver-live-orders"]["schedule"] == "All the time"
    assert found["silver-live-stock"]["schedule"] == "Every 15 minutes"


def test_a_pipeline_that_waits_for_tables(repository):
    file = repository / PIPELINE
    file.write_text(
        file.read_text().replace('"17 2 * * *"', "{tables: [silver/live/items, silver/live/refunds]}")
    )
    found = tables(repository)
    assert found["gold-shop-orders-per-town"]["schedule"] == "When items and refunds are new"


def test_only_the_rules_the_owner_decided_are_terms(repository):
    assert read_catalog(repository)["terms"] == [
        {
            "term": "A cancelled order is not a sale",
            "meaning": "It is in no measure, only in cancelled_orders.",
        }
    ]


def test_a_rule_without_an_action_stops_the_job(repository):
    """processors/SILVER_JOB_SPEC.md: `action` is optional, and `fail` is the default."""
    path = repository / PIPELINE
    action = ', "action": "quarantine"'
    assert action in path.read_text()
    path.write_text(path.read_text().replace(action, ""))
    assert tables(repository)["silver-shop-orders"]["checks"] == [
        {"text": "order_id: never empty", "action": ACTIONS["fail"]}
    ]


@pytest.mark.parametrize(
    ("file", "old", "new", "problem"),
    [
        (PIPELINE, '"keys": ["town"],', '"keys": ["town",', "gold_orders_per_town: JSONDecodeError"),
        (
            PIPELINE,
            "get('bronze', 's3://lake/bronze')",
            "get('bronze')",
            "the variable bronze has no default",
        ),
        (PIPELINE, "orders_per_town.sql", "gone.sql", "TemplateNotFound"),
        (PIPELINE, "s3://lake/gold/shop/orders_per_town", "/tmp/x", "/tmp/x is not a table of the lake"),
        (PIPELINE, "schedule:", "schedule: [", "daily.yaml"),
        (PIPELINE, '"17 2 * * *"', "{table: silver/a/b}", "daily.yaml: schedule must be a cron line or"),
        (DEFINITION, "owner: sales-team", "", "orders.yaml: owner is missing"),
        (DEFINITION, ", description: The order", "", "each column needs a name, a type and a description"),
        (
            "k8s/charts/cdc-applier/values.yaml",
            "cdc.live.shop_pg.sales.orders",
            "orders",
            "topic orders is not",
        ),
        (
            "k8s/charts/cdc-applier/values.yaml",
            "silver/live/stock",
            "silver/live/orders",
            "written by two jobs",
        ),
    ],
)
def test_a_file_that_cannot_be_read_is_named_and_the_rest_stays(repository, file, old, new, problem):
    path = repository / file
    assert old in path.read_text()
    path.write_text(path.read_text().replace(old, new))
    catalog = read_catalog(repository)
    assert any(problem in text for text in catalog["problems"]), catalog["problems"]
    assert catalog["tables"]


def test_a_definition_of_a_table_that_nobody_writes_is_a_problem(repository):
    (repository / DEFINITION).rename(repository / "analytics/tables/silver/shop/old.yaml")
    assert read_catalog(repository)["problems"] == [
        "analytics/tables/silver/shop/old.yaml: no pipeline writes this table"
    ]


def test_a_described_live_table_is_still_delta(described_live):
    table = tables(described_live)["silver-live-orders"]
    assert (table["described"], table["title"], table["format"]) == (True, "Orders (live)", "delta")
    assert [column["name"] for column in table["columns"] if column.get("personal")] == ["town"]


@pytest.mark.parametrize(
    ("file", "old", "new", "problem"),
    [
        ("silver/live/orders", "live: true\n", "", "CDC writes this table: add live: true"),
        ("silver/shop/orders", "owner:", "live: true\nowner:", "live: true, but CDC does not write it"),
    ],
)
def test_a_definition_that_is_wrong_about_live_is_a_problem(described_live, file, old, new, problem):
    path = described_live / f"analytics/tables/{file}.yaml"
    path.write_text(path.read_text().replace(old, new))
    assert read_catalog(described_live)["problems"] == [f"analytics/tables/{file}.yaml: {problem}"]


def test_a_folder_that_is_not_the_repository_is_an_error(tmp_path):
    with pytest.raises(ReadError, match="not a copy of the repository"):
        read_catalog(tmp_path)
