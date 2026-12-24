"""What a person sees before asking for a table is what the job then writes: in Trino and in DuckDB."""

from __future__ import annotations

import datetime as dt
import json
import sys
from decimal import Decimal

import pytest
import yaml
from fastapi.testclient import TestClient
from pyarrow.fs import LocalFileSystem, S3FileSystem, copy_files

from portal_server.connectors import duckdb, trino
from portal_server.try_gold import MOST_TRIED
from test_build_gold import build, catalog, request, silver  # noqa: F401 - fixtures
from test_query_engine import KEYS, REPOSITORY, app_with, minio, run, start_trino  # noqa: F401 - fixtures

ITEMS = ("order-items", [("count", None), ("sum", "order-items.quantity")])
SHIPMENTS = [("sum", "shipments.shipping_cost"), ("average", "shipments.weight_kg"), ("count", None)]
CHOICES = {
    "two tables away": (*ITEMS, [("categories.name", None), ("products.brand", None)]),
    "a time by month": (
        "shipments",
        SHIPMENTS,
        [("shipments.shipped_at", "month"), ("shipments.currency", None)],
    ),
    "a time by week": ("refunds", [("count", None)], [("refunds.requested_at", "week")]),
    "a date and a yes or no": (
        "shipments",
        [("count", None)],
        [("shipments.estimated_delivery_on", "day"), ("warehouses.is_active", None)],
        [("shipments.shipped_at", "at least", "2026-01-01")],
    ),
}


@pytest.fixture(scope="module")
def lake(minio, silver):  # noqa: F811
    """The same clean files as the job reads, in the lake."""
    folder, _ = silver
    s3 = S3FileSystem(
        endpoint_override=f"http://{minio}",
        access_key=KEYS["AWS_ACCESS_KEY_ID"],
        secret_key=KEYS["AWS_SECRET_ACCESS_KEY"],
        allow_bucket_creation=True,
    )
    s3.create_dir("lake")
    copy_files(str(folder), "lake/silver", LocalFileSystem(), s3)
    return minio


@pytest.fixture(scope="module")
def in_trino(start_tool, lake, tmp_path_factory):
    url = start_trino(start_tool, lake)
    folder = REPOSITORY / "analytics/tables"
    found = {
        path.relative_to(folder).with_suffix("").as_posix(): yaml.safe_load(path.read_text())
        for path in (folder / "silver").rglob("*.yaml")
    }
    # As the chart does.
    tables = {
        path: table
        for path, table in found.items()
        if not table.get("live") and not any(column.get("personal") for column in table["columns"])
    }
    file = tmp_path_factory.mktemp("definitions") / "tables.json"
    file.write_text(json.dumps(tables))
    job = REPOSITORY / "analytics/jobs/register_tables.py"
    run(sys.executable, "-I", job, file, TRINO_URL=url, LAKE_SILVER_URI="s3://lake/silver")
    return app_with(trino.connect({"PORTAL_TRINO_URL": url}))


@pytest.fixture(scope="module")
def in_duckdb(lake):
    keys = {"ACCESS_KEY": KEYS["AWS_ACCESS_KEY_ID"], "SECRET_KEY": KEYS["AWS_SECRET_ACCESS_KEY"]}
    place = {"URI": "s3://lake", "ENDPOINT": f"http://{lake}", **keys}
    settings = {f"PORTAL_LAKE_{name}": value for name, value in place.items()}
    return app_with(duckdb.connect({"PORTAL_DUCKDB": "yes", **settings}))


@pytest.fixture(scope="module", params=["in_trino", "in_duckdb"])
def client(request):  # noqa: F811
    return TestClient(request.getfixturevalue(request.param), base_url="http://localhost")


def shown(value):
    """As the server sends it."""
    if isinstance(value, dt.date):
        return value.isoformat()
    return float(value) if isinstance(value, Decimal) else value


@pytest.mark.parametrize("choice", CHOICES.values(), ids=CHOICES)
def test_the_rows_are_those_of_the_table_that_the_job_makes(client, build, choice):  # noqa: F811
    asked = request(*choice)
    answer = client.post("/api/query_engine/try", json=asked.recipe.model_dump(by_alias=True))
    assert answer.status_code == 200, answer.text
    tried = answer.json()

    table, definition = build(*choice)
    made = table.drop(["_gold_processed_at"])
    assert [column["name"] for column in tried["columns"]] == made.column_names
    assert [column["stored"] for column in tried["columns"]] == [
        column["type"] for column in definition["columns"][:-1]
    ]
    rows = [[shown(value) for value in row.values()] for row in made.to_pylist()]
    keys = len(definition["keys"])
    dates = [column["stored"] == "date" for column in tried["columns"][:keys]]
    # Sorted by the last split first, so that the first one decides in the end.
    for position in reversed(range(keys)):
        rows.sort(key=lambda row, at=position: row[at], reverse=dates[position])
    assert tried["more"] == (len(rows) > MOST_TRIED)
    # An average is rounded from another number in each engine.
    assert len(tried["rows"]) == min(len(rows), MOST_TRIED) > 0
    for found, expected in zip(tried["rows"], rows, strict=False):
        assert found[:keys] == expected[:keys]
        assert found[keys:] == pytest.approx(expected[keys:], abs=0.0011, nan_ok=False)


def test_an_amount_whose_currency_is_in_the_orders_is_not_shown(client):
    choice = ("order-items", [("sum", "order-items.line_total")], [("orders.currency", None)])
    asked = request(*choice).recipe.model_dump(by_alias=True)
    answer = client.post("/api/query_engine/try", json=asked)
    assert answer.status_code == 422 and "personal data" in answer.json()["error"]
