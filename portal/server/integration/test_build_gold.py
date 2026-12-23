"""Gold tables that somebody asked for: built by the real processor, and counted again in plain Python.

The silver files are made up here, from the columns of the descriptions: with empty values, times around
midnight UTC, two currencies, and keys that lead to nothing. It needs no Docker.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import shutil
import subprocess
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import jinja2
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from portal_server.build_gold import plan
from portal_server.catalog import read_catalog
from portal_server.checks import problems
from portal_server.connections.known import PLANS
from portal_server.connectors.airflow_files import AirflowFiles
from portal_server.questions import gold_table
from portal_server.requests import BuildGold, Platform

ROOT = Path(__file__).parents[3]
IDS = "silver-commerce-"
ROWS = 400
EMPTY = "(empty)"
TYPES = {
    "integer": pa.int32(),
    "bigint": pa.int64(),
    "varchar": pa.string(),
    "boolean": pa.bool_(),
    "date": pa.date32(),
    "timestamp": pa.timestamp("us", tz="UTC"),
}
WORDS = ("cancelled", "paid", "it's", "", None)
SOME = {"currency": ("EUR", "USD"), "status": WORDS, "brand": ("Acme", "Ünal", None)}


def some_value(column, chance):
    """Each key leads to a row of 1 to ROWS, or, a few times, to none."""
    name, kind = column["name"], column["type"]
    if name.endswith("_id"):
        return chance.randint(1, ROWS + 20)
    if name in SOME:
        return chance.choice(SOME[name])
    if chance.random() < 0.1:
        return None
    if kind.startswith("decimal"):
        digits = int(kind.rstrip(")").split(",")[1])
        return Decimal(chance.randint(-500, 99_999)).scaleb(-digits)
    day = dt.date(2026, 1, 1) + dt.timedelta(days=chance.randint(0, 120))
    second = chance.choice((0, 1, 43_200, 86_399))
    return {
        "integer": chance.randint(0, 9),
        "bigint": chance.randint(0, 9),
        "varchar": chance.choice("abc"),
        "boolean": chance.random() < 0.5,
        "date": day,
        "timestamp": dt.datetime.combine(day, dt.time(), dt.UTC) + dt.timedelta(seconds=second),
    }[kind]


def arrow_type(kind):
    if kind.startswith("decimal"):
        return pa.decimal128(*(int(number) for number in kind[8:-1].split(",")))
    return TYPES[kind]


@pytest.fixture(scope="module")
def silver(tmp_path_factory):
    """The folder of the silver files, and their rows."""
    folder, tables, chance = tmp_path_factory.mktemp("silver"), {}, random.Random(7)
    for file in sorted((ROOT / "analytics/tables/silver/commerce").glob("*.yaml")):
        definition = yaml.safe_load(file.read_text())
        columns = definition["columns"]
        rows = [{column["name"]: some_value(column, chance) for column in columns} for _ in range(ROWS)]
        for number, row in enumerate(rows, 1):
            row[definition["keys"][0]] = number
        schema = pa.schema([(column["name"], arrow_type(column["type"])) for column in columns])
        target = folder / "commerce" / file.stem
        target.mkdir(parents=True)
        pq.write_table(pa.Table.from_pylist(rows, schema), target / "part-00000.parquet")
        tables[file.stem] = rows
    return folder, tables


class Variables:
    """The Variables of Airflow: each folder of the lake is one here."""

    def __init__(self, silver, folder):
        self._places = {"lake_silver_uri": silver, "lake_gold_uri": folder / "gold"}
        self._places["lake_quality_uri"] = folder / "quality"

    def get(self, name, default):
        return str(self._places.get(name, default))


class Runner(AirflowFiles):
    """Runs the job of the pipeline that it writes, with the text that Airflow gives to the pod."""

    def __init__(self, silver, folder):
        self._variables = {"var": {"value": Variables(silver, folder)}, "run_id": "one-run"}

    def write(self, pipeline):
        files = super().write(pipeline)
        (task,) = yaml.safe_load(files[0].content)["tasks"]
        name, text = task["arguments"]
        job = jinja2.Template(text, undefined=jinja2.StrictUndefined).render(self._variables)
        processor = ["uv", "run", "--quiet", "--project", ROOT / "processors/duckdb/gold", "duckdb-gold"]
        result = subprocess.run(
            [*processor, name, job],
            # The gold processor has an environment of its own.
            env={key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        self.table = pq.read_table(json.loads(job)["target"]["path"])
        return files


@pytest.fixture(scope="module")
def catalog():
    return read_catalog(ROOT)


def request(base, measures, groups, filters=()):
    recipe = {
        "base": IDS + base,
        "measures": [
            {"operation": operation, **({"column": IDS + column} if column else {})}
            for operation, column in measures
        ],
        "groups": [{"column": IDS + column, "by": by} for column, by in groups],
        "filters": [{"column": IDS + name, "is": sign, "value": value} for name, sign, value in filters],
    }
    place = {"domain": "commerce", "name": "asked", "meaning": "A test", "owner": "data-team"}
    asked = {"version": 1, "kind": "build-gold", **place, "recipe": recipe}
    return BuildGold.model_validate(asked)


@pytest.fixture
def build(silver, catalog, tmp_path):
    """build(base, measures, groups, filters) -> the new table and its description."""
    folder, _ = silver
    runner = Runner(folder, tmp_path)
    platform = Platform(ROOT, catalog["tables"], catalog["owners"], catalog["domains"], list, runner)

    def made(base, measures, groups, filters=()):
        asked = request(base, measures, groups, filters)
        definition = plan(asked, platform).files[-1]
        return runner.table, yaml.safe_load(definition.content)

    return made


def by_group(rows, key):
    """The rows of each group. A row whose key is None is in none."""
    groups = defaultdict(list)
    for row in rows:
        if (found := key(row)) is not None:
            groups[found].append(row)
    return groups


def found_in(table, keys):
    """Each row of the new table, under the values of its splits."""
    rows = table.drop(["_gold_processed_at"]).to_pylist()
    found = {tuple(row.pop(key) for key in keys): row for row in rows}
    assert len(found) == len(rows)
    return found


def total(rows, column):
    """As SQL: nothing is not zero."""
    values = [row[column] for row in rows if row[column] is not None]
    return sum(values) if values else None


def index(rows, key):
    return {row[key]: row for row in rows}


def label(row, column):
    return EMPTY if row.get(column) is None else row[column]


def test_items_per_month_category_and_currency(silver, build):
    """Three tables away, without the cancelled orders."""
    _, tables = silver
    orders, products = index(tables["orders"], "order_id"), index(tables["products"], "product_id")
    categories = index(tables["categories"], "category_id")

    def key(item):
        order = orders.get(item["order_id"], {})
        if order.get("status") == "cancelled" or order.get("placed_at") is None:
            return None
        category = categories.get(products.get(item["product_id"], {}).get("category_id"), {})
        return order["placed_at"].date().replace(day=1), label(category, "name"), label(order, "currency")

    table, _ = build(
        "order-items",
        [("count", None), ("sum", "order-items.line_total"), ("sum", "order-items.quantity")],
        [("orders.placed_at", "month"), ("categories.name", None), ("orders.currency", None)],
        [("orders.status", "is not", "cancelled")],
    )
    assert found_in(table, ["placed_at_month", "name", "currency"]) == {
        group: {
            "number_of_order_items": len(rows),
            "total_line_total": total(rows, "line_total"),
            "total_quantity": total(rows, "quantity"),
        }
        for group, rows in by_group(tables["order_items"], key).items()
    }
    assert table.num_rows > 20


def test_orders_per_day_in_one_currency(silver, build):
    """The first and the last second of a UTC day, and an average."""
    _, tables = silver
    in_euro = [order for order in tables["orders"] if order["currency"] == "EUR" and order["placed_at"]]
    days = sorted({order["placed_at"].date() for order in in_euro})
    first, last = days[10], days[-10]

    def key(order):
        day = order["placed_at"] and order["placed_at"].date()
        in_time = day is not None and first <= day <= last
        return (day, label(order, "channel")) if in_time and order["currency"] == "EUR" else None

    table, _ = build(
        "orders",
        [("sum", "orders.grand_total"), ("average", "orders.grand_total")],
        [("orders.placed_at", "day"), ("orders.channel", None)],
        [
            ("orders.currency", "is", "EUR"),
            ("orders.placed_at", "at least", first.isoformat()),
            ("orders.placed_at", "at most", last.isoformat()),
        ],
    )
    found, expected = found_in(table, ["placed_at", "channel"]), by_group(tables["orders"], key)
    assert found.keys() == expected.keys() and len(found) > 20
    assert {day for day, _ in found} >= {first, last}
    for group, rows in expected.items():
        assert found[group]["total_grand_total"] == total(rows, "grand_total")
        with_total = [row for row in rows if row["grand_total"] is not None]
        average = found[group]["average_grand_total"]
        assert (average is None) == (not with_total)
        if with_total:
            assert abs(average - total(rows, "grand_total") / len(with_total)) <= Decimal("0.005")


def test_refunds_per_week_of_the_order(silver, build):
    _, tables = silver
    orders = index(tables["orders"], "order_id")

    def key(refund):
        order = orders.get(refund["order_id"], {})
        if order.get("placed_at") is None or refund["amount"] is None or refund["amount"] < Decimal("2.50"):
            return None
        day = order["placed_at"].date()
        return day - dt.timedelta(days=day.weekday()), order["currency"], label(refund, "status")

    table, _ = build(
        "refunds",
        [("sum", "refunds.amount")],
        [("orders.placed_at", "week"), ("orders.currency", None), ("refunds.status", None)],
        [("refunds.amount", "at least", "2.5")],
    )
    assert found_in(table, ["placed_at_week", "currency", "status"]) == {
        group: {"total_amount": total(rows, "amount")}
        for group, rows in by_group(tables["refunds"], key).items()
    }


def test_shipments_without_a_status(silver, build):
    """Empty and missing are one for a person; a yes or no is a split; a weight has no currency."""
    _, tables = silver
    warehouses = index(tables["warehouses"], "warehouse_id")

    def key(shipment):
        active = warehouses.get(shipment["warehouse_id"], {}).get("is_active")
        return None if shipment["status"] else (EMPTY if active is None else str(active).lower(),)

    table, _ = build(
        "shipments",
        [("count", None), ("sum", "shipments.weight_kg")],
        [("warehouses.is_active", None)],
        [("shipments.status", "is", "")],
    )
    assert found_in(table, ["is_active"]) == {
        group: {"number_of_shipments": len(rows), "total_weight_kg": total(rows, "weight_kg")}
        for group, rows in by_group(tables["shipments"], key).items()
    }
    assert table.num_rows == 3


def test_the_description_has_the_columns_and_types_of_the_files(build):
    table, definition = build(
        "products",
        [("count", None), ("sum", "products.unit_weight_kg"), ("average", "products.unit_weight_kg")],
        [("products.brand", None), ("products.launched_on", None)],
        [("products.is_active", "is", "true")],
    )
    names = {kind: name for name, kind in TYPES.items()}
    written = {
        field.name: names.get(field.type, str(field.type).replace("decimal128", "decimal").replace(" ", ""))
        for field in table.schema
    }
    assert {column["name"]: column["type"] for column in definition["columns"]} == written


@pytest.fixture
def copy(tmp_path):
    """The files of the repository, as they are now."""
    names = ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
    listed = subprocess.run(names, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in filter(None, listed.split("\0")):
        if (ROOT / name).is_file():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, tmp_path / name)
    return tmp_path


def test_the_repository_accepts_the_files_and_reads_them_back(copy, catalog, monkeypatch):
    asked = request(
        "refunds",
        [("sum", "refunds.amount"), ("average", "refunds.amount")],
        [("orders.placed_at", "day"), ("orders.currency", None)],
    )
    writer = AirflowFiles()
    platform = Platform(copy, catalog["tables"], catalog["owners"], catalog["domains"], list, writer)
    made = PLANS["build-gold"](asked, platform)
    assert problems(copy, made.files, catalog["problems"]) == []

    # "Ask this table" adds up the total, with its currency, and never the average.
    table = next(each for each in read_catalog(copy)["tables"] if each.get("path") == "gold/commerce/asked")
    assert table["schedule"] == "When refunds and orders are new"
    known = gold_table(table)
    assert set(known.totals) == known.money == {"total_amount"}

    monkeypatch.syspath_prepend(copy / "airflow/dags")
    from dag_factory.config import load_pipeline  # noqa: PLC0415 - the DAG factory of the copy

    pipeline = load_pipeline(copy / made.files[0].path)
    assert pipeline.waits_for == ("silver/commerce/refunds", "silver/commerce/orders")
    assert [task.table for task in pipeline.tasks] == ["gold/commerce/asked"]
