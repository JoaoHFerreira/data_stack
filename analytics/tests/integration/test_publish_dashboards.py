"""The dashboards against a real Metabase and a real Trino: the numbers people see, and running it again.

One Metabase serves all tests, as starting it takes most of the time; each test publishes what it needs.
"""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from lake import ANALYTICS, git_dashboards, git_definitions, git_metrics
from publish_dashboards import Metabase

pytestmark = pytest.mark.integration
ADMIN = {"METABASE_ADMIN_EMAIL": "admin@example.com", "METABASE_ADMIN_PASSWORD": "only-for-this-test-1"}
DASHBOARD = "Sales and deliveries"
ON_TIME = "On time, all currencies"
ARROW = {
    "varchar": pa.string(),
    "integer": pa.int32(),
    "bigint": pa.int64(),
    "double": pa.float64(),
    "date": pa.date32(),
    "timestamp": pa.timestamp("us", tz="UTC"),
    "decimal(18,2)": pa.decimal128(18, 2),
}


def sales(day, currency, channel, orders, **amounts):
    amounts = {"discount_amount": 0, "refund_amount": 0, **amounts}
    amounts["net_amount"] = amounts["gross_amount"] - amounts["discount_amount"] - amounts["refund_amount"]
    money = {name: Decimal(value) for name, value in amounts.items()}
    return {"day": day, "currency": currency, "channel": channel, "country": "BR", "orders": orders, **money}


def product(number, amount):
    """Every product has the same name here: the simulator also makes a few like that."""
    row = {"day": date(2026, 5, 10), "currency": "BRL", "product_id": number, "product_name": "Puzzle"}
    return {**row, "sku": f"TOY-{number}", "units": 3, "item_net_amount": Decimal(amount)}


def deliveries(carrier, on_time, late):
    return {
        "month": date(2026, 5, 1),
        "warehouse_id": 1,
        "carrier": carrier,
        "on_time": on_time,
        "late": late,
    }


GOLD = {
    "daily_sales": [
        sales(date(2026, 5, 10), "BRL", "web", 2, gross_amount=120, discount_amount=20),
        sales(date(2026, 6, 2), "BRL", "web", 1, gross_amount=50, refund_amount=100),
        sales(date(2026, 6, 3), "BRL", "store", 1, gross_amount=60),
        sales(date(2026, 6, 3), "USD", "web", 1, gross_amount=7),
        # Three orders for 11.00: an average that has no end.
        sales(date(2026, 6, 4), "USD", "store", 2, gross_amount=5, discount_amount=1),
        # Only a refund: nothing was ordered.
        sales(date(2026, 6, 5), "EUR", "web", 0, gross_amount=0, refund_amount=30),
    ],
    "product_sales": [product(1, 100), product(2, 40), {**product(3, 5), "product_name": None, "sku": None}],
    "delivery_performance": [deliveries("ups", 3, 1), deliveries("loggi", 1, 3), deliveries("new", 0, 0)],
}


def run_job(name, folder, environment, *contents):
    files = [folder / f"{number}.json" for number in range(len(contents))]
    for file, content in zip(files, contents, strict=True):
        file.write_text(json.dumps(content))
    return subprocess.run(
        [sys.executable, "-I", ANALYTICS / f"jobs/{name}.py", *files],
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=False,
    )


def gold_definitions():
    """Dashboards read gold only, so the clean tables are not needed here."""
    return {path: table for path, table in git_definitions().items() if path.startswith("gold/")}


@pytest.fixture(scope="module")
def gold(s3, bucket, trino_url, tmp_path_factory):
    """The gold tables, with the rows that `GOLD` has. Gives the function that registers them in Trino."""

    def register(definitions):
        lake = {"TRINO_URL": trino_url, "LAKE_GOLD_URI": f"s3://{bucket}/gold"}
        job = run_job("register_tables", tmp_path_factory.mktemp("job"), lake, definitions)
        assert job.returncode == 0, job.stdout + job.stderr

    for path, table in gold_definitions().items():
        schema = pa.schema({column["name"]: ARROW[column["type"]] for column in table["columns"]})
        written = datetime(2026, 6, 4, tzinfo=UTC)
        rows = [{**row, "_gold_processed_at": written} for row in GOLD.get(path.rsplit("/", 1)[1], [])]
        body = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows, schema), body)
        s3.put_object(Bucket=bucket, Key=f"{path}/part-00000.parquet", Body=body.getvalue())
    register(gold_definitions())
    yield register
    for path in gold_definitions():
        s3.delete_object(Bucket=bucket, Key=f"{path}/part-00000.parquet")


@pytest.fixture(scope="module")
def publish(gold, trino_url, metabase_url, tmp_path_factory):
    """Run the job as its own process, like in the pod."""
    place = {
        "METABASE_URL": metabase_url,
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": trino_url.rsplit(":", 1)[1],
    }

    def run(dashboards, **changed):
        environment = {**place, **ADMIN, **changed}
        return run_job(
            "publish_dashboards", tmp_path_factory.mktemp("job"), environment, dashboards, git_metrics()
        )

    first = run(git_dashboards())
    assert first.returncode == 0, first.stdout + first.stderr
    assert set(json.loads(first.stdout)["actions"].values()) == {"created"}
    return run


def published(job):
    assert job.returncode == 0, job.stdout + job.stderr
    return json.loads(job.stdout)


@pytest.fixture
def metabase(publish, metabase_url):
    metabase = Metabase(metabase_url)
    assert metabase.log_in(*ADMIN.values()) is False, "the job created the administrator"
    return metabase


def shown(metabase, dashboard, currency):
    """What each card of the dashboard shows when somebody chooses the currency."""
    content = metabase.call("GET", f"/api/dashboard/{dashboard}")
    parameter = content["parameters"][0]["id"]
    rows = {}
    for card in content["dashcards"]:
        chosen = [
            {"id": parameter, "value": [currency], "target": mapping["target"]}
            for mapping in card["parameter_mappings"]
        ]
        path = f"/api/dashboard/{dashboard}/dashcard/{card['id']}/card/{card['card_id']}/query"
        rows[card["card"]["name"]] = metabase.call("POST", path, {"parameters": chosen})["data"]["rows"]
    return rows


def test_the_dashboard_shows_the_numbers_of_the_chosen_currency(publish, metabase):
    result = published(publish(git_dashboards()))
    assert result["failing"] == {}
    brl = shown(metabase, result["dashboards"][DASHBOARD], "BRL")
    assert brl["Net sales"] == [[110]]
    assert brl["Orders"] == [[4]]
    assert brl["Average order value"] == [[52.5]]
    assert brl[ON_TIME] == [[0.5]]
    assert [(month[:7], amount) for month, amount in brl["Net sales per month"]] == [
        ("2026-05", 100),
        ("2026-06", 10),
    ]
    assert brl["Net sales per channel"] == [["store", 60], ["web", 50]]
    assert brl["Ten best-selling products"] == [
        ["Puzzle (TOY-1)", 100],
        ["Puzzle (TOY-2)", 40],
        ["Product 3", 5],
    ]
    assert brl["On time per carrier, all currencies"] == [["ups", 0.75], ["loggi", 0.25], ["new", None]]
    usd = shown(metabase, result["dashboards"][DASHBOARD], "USD")
    assert (usd["Net sales"], usd["Orders"], usd[ON_TIME]) == ([[11]], [[3]], [[0.5]])
    assert usd["Average order value"] == [[pytest.approx(11 / 3, abs=0.005)]]
    assert [amount for _, amount in usd["Net sales per month"]] == [11]
    assert usd["Net sales per channel"] == [["web", 7], ["store", 4]]
    eur = shown(metabase, result["dashboards"][DASHBOARD], "EUR")
    assert (eur["Net sales"], eur["Orders"], eur["Average order value"]) == ([[-30]], [[0]], [[None]])


def test_running_it_again_keeps_the_same_dashboard(publish, metabase):
    def cards():
        result = published(publish(git_dashboards()))
        assert set(result["actions"].values()) == {"updated"}
        content = metabase.call("GET", f"/api/dashboard/{result['dashboards'][DASHBOARD]}")
        return {(card["card"]["name"], card["card_id"]) for card in content["dashcards"]}

    assert cards() == cards()
    engines = [database["engine"] for database in metabase.call("GET", "/api/database")["data"]]
    assert engines.count("starburst") == 1


def test_git_wins_in_its_collection_and_nowhere_else(publish, metabase):
    dashboard = metabase.call(
        "GET", f"/api/dashboard/{published(publish(git_dashboards()))['dashboards'][DASHBOARD]}"
    )
    total = next(card["card"] for card in dashboard["dashcards"] if card["card"]["name"] == "Net sales")
    own = {key: total[key] for key in ("dataset_query", "display", "visualization_settings")}
    mine = metabase.call("POST", "/api/card", {**own, "name": "Mine", "collection_id": None})
    metabase.call("PUT", f"/api/card/{total['id']}", {"display": "table"})

    fewer = copy.deepcopy(git_dashboards())
    cards = next(iter(fewer.values()))["cards"]
    cards[:] = [card for card in cards if card["name"] != ON_TIME]
    assert published(publish(fewer))["actions"][ON_TIME] == "removed"

    assert metabase.call("GET", f"/api/card/{total['id']}")["display"] == "scalar"
    assert metabase.call("GET", f"/api/card/{mine['id']}")["archived"] is False
    assert published(publish(git_dashboards()))["actions"][ON_TIME] == "created"


def test_a_card_that_cannot_be_read_is_reported(publish, gold):
    changed = copy.deepcopy(gold_definitions())
    columns = changed["gold/commerce/daily_sales"]["columns"]
    next(column for column in columns if column["name"] == "orders")["type"] = "date"
    gold(changed)
    try:
        assert set(published(publish(git_dashboards()))["failing"]) == {"Orders", "Average order value"}
    finally:
        gold(gold_definitions())


def test_another_password_ends_with_1_and_says_what_to_do(publish):
    job = publish(git_dashboards(), METABASE_ADMIN_PASSWORD="another-1")
    assert job.returncode == 1
    assert "put those in the Secret" in json.loads(job.stdout)["error"]
    assert "another-1" not in job.stdout + job.stderr


def test_without_trino_it_ends_with_1(publish):
    job = publish(git_dashboards(), TRINO_PORT="9")
    assert (job.returncode, json.loads(job.stdout)["status"]) == (1, "error")
    published(publish(git_dashboards()))
