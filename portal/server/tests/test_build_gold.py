"""A gold table that somebody asked for, on the tables of this repository. No value becomes SQL."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import sqlglot
import yaml
from sqlglot import exp

from portal_server.build_gold import plan
from portal_server.catalog import read_catalog
from portal_server.connectors.airflow_files import AirflowFiles
from portal_server.gold_sql import read_totals
from portal_server.requests import BuildGold, Platform, RequestError

ROOT = Path(__file__).parents[3]
IDS = "silver-commerce-"
COUNT = {"operation": "count"}


class Writer(AirflowFiles):
    """Keeps what it is asked to write."""

    def write(self, pipeline):
        self.pipeline = pipeline
        return super().write(pipeline)


@pytest.fixture(scope="module")
def catalog():
    return read_catalog(ROOT)


@pytest.fixture
def platform(catalog):
    return Platform(
        root=ROOT,
        tables=catalog["tables"],
        owners=catalog["owners"],
        domains=catalog["domains"],
        source_tables=list,
        writer=Writer(),
    )


def total(column, operation="sum"):
    return {"operation": operation, "column": IDS + column}


def split(column, by=None):
    return {"column": IDS + column, "by": by}


def only(column, sign, value):
    return {"column": IDS + column, "is": sign, "value": value}


def asked(base, measures, groups=(), filters=(), **more):
    recipe = {"base": IDS + base, "measures": measures, "groups": groups, "filters": filters}
    request = {
        "version": 1,
        "kind": "build-gold",
        "domain": "commerce",
        "name": "my_table",
        "meaning": "One row per day",
        "owner": "data-team",
        "recipe": recipe,
    }
    return BuildGold.model_validate({**request, **more})


def query_of(platform, *recipe, **more):
    plan(asked(*recipe, **more), platform)
    return platform.writer.pipeline.steps[0].job["query"]


def words(sql):
    return " ".join(sql.split())


DAILY = (
    "order-items",
    [
        COUNT,
        total("order-items.line_total"),
        total("order-items.quantity"),
        total("order-items.quantity", "average"),
    ],
    [split("orders.placed_at", "month"), split("categories.name"), split("orders.currency")],
    [only("orders.status", "is not", "cancelled")],
)


def test_the_pipeline_waits_for_the_tables_that_it_reads(platform):
    made = plan(asked(*DAILY), platform)
    pipeline = platform.writer.pipeline
    (step,) = pipeline.steps
    names = ["order_items", "orders", "products", "categories"]

    assert (pipeline.domain, pipeline.name, pipeline.owner) == ("commerce", "gold_my_table", "data-team")
    assert pipeline.schedule is None
    assert pipeline.after_tables == tuple(f"silver/commerce/{name}" for name in names)
    assert (step.name, step.image, step.secret) == ("gold_my_table", "duckdb-gold", None)
    assert step.job["inputs"] == {name: {"path": f"${{lake.silver}}/commerce/{name}"} for name in names}
    assert step.job["keys"] == ["placed_at_month", "name", "currency"]
    assert step.job["target"] == {"path": "${lake.gold}/commerce/my_table"}
    assert [file.path for file in made.files] == [
        "airflow/dags/domains/commerce/gold_my_table.yaml",
        "analytics/tables/gold/commerce/my_table.yaml",
    ]


def test_the_query(platform):
    assert words(query_of(platform, *DAILY)) == words("""
        SELECT
          CAST(DATE_TRUNC('MONTH', CAST(orders.placed_at AT TIME ZONE 'UTC' AS DATE)) AS DATE)
            AS placed_at_month,
          COALESCE(categories.name, '(empty)') AS name,
          COALESCE(orders.currency, '(empty)') AS currency,
          COUNT(*) AS number_of_order_items,
          CAST(SUM(order_items.line_total) AS DECIMAL(18, 2)) AS total_line_total,
          CAST(SUM(order_items.quantity) AS BIGINT) AS total_quantity,
          CAST(AVG(order_items.quantity) AS DOUBLE) AS average_quantity
        FROM order_items
        LEFT JOIN orders ON orders.order_id = order_items.order_id
        LEFT JOIN products ON products.product_id = order_items.product_id
        LEFT JOIN categories ON categories.category_id = products.category_id
        WHERE NOT orders.placed_at IS NULL AND orders.status IS DISTINCT FROM 'cancelled'
        GROUP BY 1, 2, 3
    """)


def test_the_new_table_can_be_asked_and_its_sums_add_up(platform):
    """What the portal reads back from the query: "Ask this table" adds up these columns, and no average."""
    totals = read_totals(query_of(platform, *DAILY), ["placed_at_month", "name", "currency"])
    assert set(totals) == {"number_of_order_items", "total_line_total", "total_quantity"}


def test_the_definition_is_one_that_the_repository_accepts(platform, tmp_path):
    file = plan(asked(*DAILY, meaning="Sales: by month\n# and 'more'"), platform).files[-1]
    written = tmp_path / "tables" / Path(file.path).relative_to("analytics/tables")
    written.parent.mkdir(parents=True)
    written.write_text(file.content)
    content = yaml.safe_load(file.content)

    assert content["description"] == (
        "Sales: by month # and 'more'. Only: status is not cancelled; rows with a placed_at"
    )
    assert content["keys"] == ["placed_at_month", "name", "currency"]
    assert {column["name"]: column["type"] for column in content["columns"]} == {
        "placed_at_month": "date",
        "name": "varchar",
        "currency": "varchar",
        "number_of_order_items": "bigint",
        "total_line_total": "decimal(18,2)",
        "total_quantity": "bigint",
        "average_quantity": "double",
        "_gold_processed_at": "timestamp",
    }
    analytics = ROOT / "analytics"
    check = subprocess.run(
        [sys.executable, analytics / "tools/check_tables.py", "--tables", tmp_path / "tables"],
        env={"PYTHONPATH": str(analytics / "jobs")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_a_value_cannot_end_the_block_of_the_query(platform):
    value = [only("orders.status", "is", "```` @somebody")]
    body = plan(asked("orders", [COUNT], [split("orders.channel")], value), platform).body
    assert "\n`````sql\nSELECT" in body and body.count("\n`````\n") == 1


def test_the_text_for_the_one_who_accepts_it(platform):
    made = plan(asked(*DAILY, meaning="Ask @somebody `now`"), platform)
    assert made.title == "New gold table: My table"
    for part in (
        "## What",
        "`Ask @somebody 'now'`",
        "- `status` is not `cancelled`",
        "- rows with a `placed_at`",
        "- Name; (empty) when nothing is written (`name`)",
        "`silver/commerce/order_items`, `silver/commerce/orders`, `silver/commerce/products` and",
        "**The business rules are not in it.**",
        "docs/business-rules.md",
        "```sql\nSELECT\n",
        "## Why",
        "## Reference docs",
    ):
        assert part in made.body


@pytest.mark.parametrize(
    ("groups", "names"),
    [
        ([split("products.name"), split("categories.name")], ["products_name", "categories_name"]),
        ([split("order-items.sku"), split("products.sku")], ["sku", "products_sku"]),
        ([split("orders.placed_at"), split("orders.placed_at", "week")], ["placed_at", "placed_at_week"]),
        ([split("products.is_active"), split("products.launched_on")], ["is_active", "launched_on"]),
    ],
)
def test_the_names_of_the_splits(platform, groups, names):
    query = sqlglot.parse_one(query_of(platform, "order-items", [COUNT], groups), dialect="duckdb")
    assert query.named_selects[:-1] == names


@pytest.mark.parametrize(
    ("condition", "sql"),
    [
        (
            only("orders.placed_at", "at least", "2026-05-01"),
            "CAST(orders.placed_at AT TIME ZONE 'UTC' AS DATE) >= CAST('2026-05-01' AS DATE)",
        ),
        (
            only("products.launched_on", "at most", "2026-05-01"),
            "products.launched_on <= CAST('2026-05-01' AS DATE)",
        ),
        (only("order-items.quantity", "at least", "2"), "order_items.quantity >= 2"),
        (only("order-items.line_total", "is", "-1.50"), "order_items.line_total = -1.50"),
        (only("order-items.line_total", "at most", "1e3"), "order_items.line_total <= 1000"),
        (only("products.is_active", "is", "true"), "products.is_active = TRUE"),
        (only("orders.status", "is", ""), "COALESCE(orders.status, '') = ''"),
        (only("orders.status", "is", "it's; DROP TABLE x --"), "orders.status = 'it''s; DROP TABLE x --'"),
        (only("orders.status", "is", "\\' OR 1=1"), "orders.status = '\\'' OR 1=1'"),
    ],
)
def test_a_value_is_a_text_a_number_or_a_date(platform, condition, sql):
    query = query_of(platform, "order-items", [COUNT], [split("order-items.sku")], [condition])
    assert words(sql) in words(query)
    tree = sqlglot.parse(query, dialect="duckdb")
    assert len(tree) == 1 and len(list(tree[0].find_all(exp.Where))) == 1


SKU = [split("order-items.sku")]
MONEY = [total("order-items.line_total")]


@pytest.mark.parametrize(
    ("recipe", "message"),
    [
        (("order-items", [COUNT]), "Choose at least one split"),
        (("nothing", [COUNT], SKU), "Choose a clean table"),
        (
            ("order-items", [COUNT], [split("shipments.carrier")]),
            "`silver-commerce-shipments.carrier` cannot be used",
        ),
        (("order-items", [COUNT], [split("orders.nothing")]), "it is not there, or no key leads to it"),
        (("order-items", [COUNT], [split("orders._record_hash")]), "it is not there, or no key leads to it"),
        (
            ("order-items", [COUNT], [split("orders.ship_to_city")]),
            "ship_to_city says something about a person",
        ),
        (
            ("order-items", [COUNT], SKU, [only("orders.customer_id", "is", "7")]),
            "customer_id says something about",
        ),
        (("order-items", [COUNT], [split("order-items.sku", "day")]), "Sku is not a date: it has no day"),
        (("order-items", [COUNT], [split("order-items.order_id")]), "Order id makes no groups"),
        (("order-items", [COUNT], [split("order-items.unit_price")]), "Unit price makes no groups"),
        (("order-items", [COUNT, COUNT], SKU), "Number of order items is there twice"),
        (("order-items", [COUNT], SKU * 2), "Sku is there twice"),
        (
            ("order-items", [total("orders.grand_total")], SKU),
            "would count again for each row of order_items",
        ),
        (("order-items", [total("order-items.product_id")], SKU), "Product id is not an amount"),
        (("order-items", [total("order-items.sku")], SKU), "Sku is not an amount"),
        (("order-items", [{"operation": "sum"}], SKU), "cannot be used with order_items"),
        (("order-items", MONEY, SKU), "Line total is an amount: split by currency"),
        (("order-items", MONEY, SKU, [only("orders.currency", "is not", "EUR")]), "split by currency"),
        (("refunds", [total("refunds.amount")], [split("refunds.reason")]), "Amount is an amount"),
        (
            ("orders", [COUNT], [split("orders.status")], [only("orders.status", "at least", "a")]),
            "the same or not",
        ),
        (
            ("orders", [COUNT], [split("orders.status")], [only("orders.placed_at", "is", "May")]),
            "year-month-day",
        ),
        (
            ("orders", [COUNT], [split("orders.status")], [only("orders.tax_total", "is", "NaN")]),
            "is a number",
        ),
        (
            ("orders", [COUNT], [split("orders.status")], [only("orders.tax_total", "is", "1 OR 1")]),
            "is a number",
        ),
        (
            ("products", [COUNT], [split("products.brand")], [only("products.is_active", "is", "x")]),
            "true or false",
        ),
        *[
            (
                ("orders", [COUNT], [split("orders.status")], [only("orders.status", "is", text)]),
                "cannot have {{",
            )
            for text in ("{{ var.value.x }}", "{% raw %}", "{# x", "${lake.gold}")
        ],
    ],
)
def test_what_would_be_wrong_is_refused(platform, recipe, message):
    with pytest.raises(RequestError) as error:
        plan(asked(*recipe), platform)
    assert message in str(error.value)


@pytest.mark.parametrize(
    "recipe",
    [
        ("order-items", MONEY, SKU, [only("orders.currency", "is", "EUR")]),
        ("order-items", MONEY, [split("orders.currency")]),
        ("shipments", [total("shipments.shipping_cost")], [split("shipments.currency")]),
        ("shipments", [total("shipments.weight_kg")], [split("warehouses.city")]),
        (
            "shipment-events",
            [COUNT],
            [split("shipment-events.event_type"), split("shipment-events.event_time")],
        ),
    ],
)
def test_one_currency_or_no_money_is_fine(platform, recipe):
    assert query_of(platform, *recipe)


@pytest.mark.parametrize(
    ("base", "label"),
    [("shipments", "shipment-events.event_type"), ("shipment-events", "shipments.carrier")],
)
def test_no_way_uses_a_part_of_a_key(platform, base, label):
    """One shipment has many events. As `lookups` of the page, which offers no such column."""
    with pytest.raises(RequestError, match="no key leads to it"):
        plan(asked(base, [COUNT], [split(label)]), platform)


def test_live_tables_are_not_read_also_when_they_are_described(platform, catalog):
    live = [table for table in catalog["tables"] if table.get("format") == "delta"]
    assert [table["id"] for table in live if not table["described"]] == []
    for table in live:
        recipe = {"base": table["id"], "measures": [COUNT], "groups": [split("orders.status")]}
        with pytest.raises(RequestError, match="Choose a clean table"):
            plan(asked("orders", [COUNT], recipe=recipe), platform)


def test_an_undescribed_table_is_not_read(platform, catalog):
    orders = next(table for table in catalog["tables"] if table["id"] == IDS + "orders")
    others = [table for table in catalog["tables"] if table is not orders]
    unknown = replace(platform, tables=[*others, {**orders, "described": False}])
    with pytest.raises(RequestError, match="Choose a clean table"):
        plan(asked("orders", [COUNT], [split("orders.status")]), unknown)


def test_two_domains_with_the_same_table(platform, catalog):
    orders = next(table for table in catalog["tables"] if table["id"] == IDS + "orders")
    other = {**orders, "id": "silver-shop-orders", "path": "silver/shop/orders"}
    both = replace(platform, tables=[*catalog["tables"], other])
    plan(asked("orders", [COUNT], [split("orders.status")]), both)
    (step,) = platform.writer.pipeline.steps
    assert list(step.job["inputs"]) == ["commerce_orders"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": "daily_sales"}, "commerce has a table daily_sales already"),
        ({"domain": "nowhere"}, "There is no domain nowhere"),
        ({"owner": "nobody"}, "nobody is not a team yet"),
    ],
)
def test_the_place_is_new_and_known(platform, change, message):
    with pytest.raises(RequestError, match=message):
        plan(asked(*DAILY, **change), platform)
