"""The lineage connection on the small copy of the repository."""

from __future__ import annotations

import json

import pytest
from stack_lineage.model import Transformation

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, add_connections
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
    applier = repository / APPLIER
    spec = "spec:\n      version: 1\n      kafka: {bootstrap_servers: 'k:9092', group_id: g}\n      source: "
    first, second = applier.read_text().split("spec:")[1:]
    start = applier.read_text().split("spec:")[0]
    applier.write_text(f"{start}{spec}{{connector: postgres}}{first}{spec}{{connector: mysql}}{second}")
    # Only the shop has a connector that is installed: the one of the stock is only a file.
    templates = repository / "k8s/charts/kafka/files/connectors/templates"
    templates.mkdir(parents=True)
    (templates / "postgres.defaults.env").write_text("DB_HOST=db\n")
    (templates / "postgres.json").write_text(json.dumps({"name": "shop", "config": CONNECTOR}))
    (templates.parent / "instances").symlink_to(repository / "cdc/connectors/instances")
    (repository / KAFKA).write_text("connectors: {items: [{instance: live/shop.env}]}\n")


PIPELINE = "airflow/dags/domains/shop/daily.yaml"
APPLIER = "k8s/charts/cdc-applier/values.yaml"
KAFKA = "k8s/charts/kafka/values.yaml"
DEFINITIONS = "analytics/tables/silver"
CONNECTOR = {
    "connector.class": "io.debezium.connector.postgresql.PostgresConnector",
    "topic.prefix": "cdc.{{DOMAIN}}.{{SOURCE_NAME}}",
    "table.include.list": "sales.orders",
    "database.hostname": "{{DB_HOST}}",
    "database.dbname": "{{DB_NAME}}",
}


class Lake:
    """What the lake says about the live orders: all their columns, one with the name of an old setting."""

    kind = title = "lake"

    def read(self, _tables):
        columns = {name: {"stored": "string"} for name in ("town", "_cdc_op", "_deleted")}
        return Additions({"silver-live-orders": {"lake": {"format": "delta"}, "columns": columns}})


def catalog(root, *tools):
    return add_connections(read_catalog(root), [connect({}, root), *tools])


def copy_without_names(repository):
    path = repository / PIPELINE
    text = path.read_text()
    start, end = text.index("WITH new AS"), text.index("{%- endset %}")
    path.write_text(f"{text[:start]}SELECT * FROM sales.orders{text[end:]}")


def table(content, table_id):
    return next(table for table in content["tables"] if table["id"] == table_id)


def columns(content, table_id):
    return {column["name"]: column for column in table(content, table_id)["columns"]}


def test_it_is_on_without_settings(repository):
    assert [found.kind for found in connections({}, repository)] == ["lineage"]


def test_a_column_is_followed_back_to_the_system(repository):
    content = catalog(repository)
    assert (answered(content), away(content)) == (["files", "lineage"], {})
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


def test_a_live_table_without_the_lake_says_why_its_columns_are_not_known(repository):
    found = table(catalog(repository), "silver-live-orders")
    assert "lineage" not in found
    assert found["columns"] == []
    assert found["columnsUnknown"] == (
        "every column of the company system is copied under its own name, "
        "and only the lake says which ones have arrived"
    )


def test_a_live_table_is_followed_with_the_columns_of_the_lake(repository):
    content = catalog(repository, Lake())
    assert "columnsUnknown" not in table(content, "silver-live-orders")
    live = columns(content, "silver-live-orders")
    assert (live["town"]["from"], live["town"]["how"]) == (["source-shop-sales-orders.town"], "unchanged")
    assert live["_cdc_op"]["generated"] and live["_deleted"]["generated"]
    assert columns(content, "source-shop-sales-orders")["town"]["seenByLineage"]


def test_a_live_table_is_followed_with_its_definition(repository):
    path = repository / DEFINITIONS / "live/orders.yaml"
    path.parent.mkdir()
    path.write_text((repository / DEFINITIONS / "shop/orders.yaml").read_text())
    content = catalog(repository)
    assert columns(content, "silver-live-orders")["town"]["from"] == ["source-shop-sales-orders.town"]
    assert "columnsUnknown" not in table(content, "silver-live-orders")


def test_a_live_table_without_a_known_connector_is_not_followed(repository):
    reason = table(catalog(repository), "silver-live-stock")["columnsUnknown"]
    assert "its connector is not given" in reason
    (repository / KAFKA).unlink()
    found = table(catalog(repository), "silver-live-orders")
    assert "columnsUnknown" not in found
    assert "cannot read k8s/charts/kafka/values.yaml" in found["lineage"]
    assert str(repository) not in found["lineage"]


def test_a_live_job_that_cannot_be_read_is_named(repository):
    path = repository / APPLIER
    path.write_text(path.read_text().replace("group_id: g", "group_id: g, mirror: x", 1))
    content = catalog(repository)
    found = table(content, "silver-live-orders")
    assert found["lineage"].startswith("the lineage tool does not follow this table; it cannot read")
    assert "mirror" in found["lineage"] and str(repository) not in found["lineage"]
    assert "lineage" not in table(content, "silver-live-stock")


def test_the_definition_says_which_columns_a_job_copies_without_naming_them(repository):
    copy_without_names(repository)
    content = catalog(repository)
    assert columns(content, "silver-shop-orders")["town"]["from"] == ["bronze-shop-orders.town"]
    assert columns(content, "bronze-shop-orders")["town"]["from"] == ["source-shop-sales-orders.town"]
    # Nobody has described bronze: it may have more columns than the ones that silver reads.
    reason = table(content, "bronze-shop-orders")["columnsUnknown"]
    assert reason.startswith("the job does not name every column")


def test_a_described_column_that_the_lake_does_not_have_is_not_followed(repository):
    copy_without_names(repository)
    news = {"lake": {"format": "parquet"}, "columns": {"town": {"missing": True}}}
    lake = Lake()
    lake.read = lambda _tables: Additions({"silver-shop-orders": news})
    clean = columns(catalog(repository, lake), "silver-shop-orders")
    assert (clean["town"]["from"], clean["town"]["unknown"]) == ([], "it is not in the files of the lake")
    assert clean["order_id"]["from"] == ["bronze-shop-orders.order_id"]


LOADED = "2026-12-22T02:17:05.123456+00:00"


def lake_with(raw_loaded, clean_loaded, **raw_types):
    """What the lake says about the raw and the clean orders: which load they hold, and the types."""
    types = {"order_id": "bigint", "town": "string"}
    news = {
        table_id: {
            "lake": {"format": "parquet", "loaded": loaded},
            "columns": {name: {"stored": kind} for name, kind in stored.items()},
        }
        for table_id, loaded, stored in (
            ("bronze-shop-orders", raw_loaded, types | raw_types),
            ("silver-shop-orders", clean_loaded, types),
        )
    }
    lake = Lake()
    lake.read = lambda _tables: Additions(news)
    return lake


def clean_all_text(repository):
    path = repository / PIPELINE
    transform = '"transform": {"trim": true, "cast": {"order_id": "bigint"}}, "deduplicate"'
    path.write_text(path.read_text().replace('"deduplicate"', transform))


def how(repository, *tools):
    found = columns(catalog(repository, *tools), "silver-shop-orders")
    return found["order_id"]["how"], found["town"]["how"]


def test_the_types_of_the_raw_table_say_which_columns_are_text(repository):
    clean_all_text(repository)
    trimmed = "spaces at the ends removed"
    maybe = f"if it is text: {trimmed}"
    unsure = (f"changed to the type bigint, {maybe}", f"maybe changed: {maybe}")
    assert how(repository) == unsure
    assert how(repository, lake_with(LOADED, LOADED)) == ("changed to the type bigint", trimmed)
    # A number that the company system keeps as text: only the raw table shows it.
    as_text = lake_with(LOADED, LOADED, order_id="string")
    assert how(repository, as_text) == (f"{trimmed}, changed to the type bigint", trimmed)
    # A type without a name proves nothing.
    assert how(repository, lake_with(LOADED, LOADED, town="other"))[1] == unsure[1]


@pytest.mark.parametrize(
    ("raw", "clean"),
    [(LOADED, "2026-12-21T02:17:05.654321+00:00"), (LOADED, None), (None, LOADED), (None, None)],
)
def test_the_raw_table_of_another_load_does_not_say_what_was_text(repository, raw, clean):
    """It was loaded again and the clean table was not: a column may have had another type before."""
    clean_all_text(repository)
    assert all("if it is text" in words for words in how(repository, lake_with(raw, clean)))


def test_the_definition_answers_for_a_star_in_gold(repository):
    copy_without_names(repository)
    query = "SELECT kind AS town, count(*) AS orders FROM (SELECT *, town AS kind FROM orders) GROUP BY 1\n"
    (repository / "airflow/dags/domains/shop/gold/orders_per_town.sql").write_text(query)
    town = columns(catalog(repository), "gold-shop-orders-per-town")["town"]
    assert town["from"] == ["silver-shop-orders.town"]
    (repository / DEFINITIONS / "shop/orders.yaml").unlink()
    assert "`kind` may have" in columns(catalog(repository), "gold-shop-orders-per-town")["town"]["unknown"]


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


def cards(content, table_id):
    found = {name: column.get("cards", []) for name, column in columns(content, table_id).items()}
    return {name: [(card["name"], card["use"]) for card in listed] for name, listed in found.items()}


def write_dashboard(repository, name, *cards):
    folder = repository / "analytics/dashboards/shop"
    folder.mkdir(parents=True, exist_ok=True)
    listed = [{"name": card, "sql": sql} for card, sql in cards]
    (folder / f"{name}.yaml").write_text(json.dumps({"name": name, "cards": listed}))


def test_which_cards_use_a_column_of_gold(repository):
    write_dashboard(
        repository,
        "Shop",
        ("all", "SELECT sum(orders) AS n FROM gold_shop.orders_per_town WHERE town <> 'x'"),
        ("towns", "SELECT town FROM gold_shop.orders_per_town"),
        ("odd", "SELECT my_function(orders) AS n FROM gold_shop.orders_per_town"),
        ("clean", "SELECT count(*) AS n FROM silver_shop.orders WHERE town = 'x'"),
    )
    content = catalog(repository)
    found = cards(content, "gold-shop-orders-per-town")
    assert found["orders"] == [("all", "shows"), ("odd", "unknown")]
    assert found["town"] == [("all", "decides"), ("towns", "shows"), ("odd", "unknown")]
    assert ("clean", "decides") in cards(content, "silver-shop-orders")["town"]
    assert columns(content, "gold-shop-orders-per-town")["town"]["cards"][0]["dashboard"] == "Shop"


def test_a_card_uses_the_columns_of_the_metric_that_it_names(repository):
    write_dashboard(repository, "Shop", ("total", "SELECT metric(total) AS n FROM gold_shop.orders_per_town"))
    unknown = cards(catalog(repository), "gold-shop-orders-per-town")
    assert unknown["orders"] == unknown["town"] == [("total", "unknown")]
    folder = repository / "analytics/metrics/shop"
    folder.mkdir(parents=True)
    (folder / "total.yaml").write_text("formula: sum(orders)\n")
    found = cards(catalog(repository), "gold-shop-orders-per-town")
    assert found["orders"] == [("total", "shows")] and found["town"] == []


def test_a_dashboard_that_cannot_be_read_can_use_every_column(repository):
    """Without it the page would say that nothing uses the column."""
    write_dashboard(repository, "Shop", ("towns", "SELECT town FROM gold_shop.orders_per_town"))
    (repository / "analytics/dashboards/shop/broken.yaml").write_text("name: Broken\n")
    content = catalog(repository)
    found = cards(content, "gold-shop-orders-per-town")
    broken = ("analytics/dashboards/shop/broken.yaml", "unknown")
    assert found["town"] == [("towns", "shows"), broken] and found["orders"] == [broken]
    assert broken in cards(content, "silver-shop-orders")["town"]


def test_without_dashboards_no_column_has_cards(repository):
    assert not any("cards" in column for item in catalog(repository)["tables"] for column in item["columns"])
