"""The lake with a folder as bucket: the same files, written with the same libraries."""

from __future__ import annotations

import json
import os
import time
from datetime import timedelta

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from deltalake import DeltaTable, write_deltalake
from fastapi.testclient import TestClient

from conftest import away
from portal_server.app import create_app
from portal_server.connections import add_connections, lake
from portal_server.connections.known import connections
from portal_server.connections.lake import connect
from portal_server.connectors import object_store

ORDERS = "silver-shop-orders"


@pytest.fixture
def bucket(tmp_path):
    folder = tmp_path / "bucket"
    folder.mkdir()
    return folder


def write(path, hours_ago: float = 0, **columns) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path)
    when = time.time() - hours_ago * 3600
    os.utime(path, (when, when))


def orders(bucket, rows: int = 2, hours_ago: float = 0) -> None:
    write(
        bucket / "silver/shop/orders/part-0.parquet",
        hours_ago,
        order_id=list(range(rows)),
        town=["Secretville"] * rows,
        note=["new in the files"] * rows,
    )


def client(repository, bucket) -> TestClient:
    found = connections({"PORTAL_LAKE_URI": str(bucket)}, repository)
    return TestClient(create_app(repository, repository / "page", ["localhost"], found), "http://localhost")


def tables(repository, bucket) -> dict:
    content = client(repository, bucket).get("/api/catalog").json()
    assert not {"lake", "quality"} & set(away(content))
    return {table["id"]: table for table in content["tables"]}


def test_without_an_address_the_lake_is_not_connected(repository):
    assert connect({}, repository) is None


def test_rows_size_age_and_real_columns(repository, bucket):
    orders(bucket, rows=3, hours_ago=30)
    write(bucket / "silver/shop/orders/_temporary/part-9.parquet", order_id=[9])
    table = tables(repository, bucket)[ORDERS]
    assert (table["lake"]["rows"], table["lake"]["format"], table["age"]) == (3, "parquet", 30)
    columns = {column["name"]: column for column in table["columns"]}
    assert (columns["order_id"]["stored"], columns["order_id"]["type"]) == ("bigint", "number")
    assert columns["note"]["title"] == "Note"
    assert columns["town"]["personal"] is True


def test_the_load_that_a_table_holds(repository, bucket):
    first = lake.datetime(2026, 12, 22, 2, 17, 5, 123456, tzinfo=lake.UTC)
    path = "silver/shop/orders/part-{}.parquet"
    for number in range(2):
        write(bucket / path.format(number), order_id=[number, 9], _ingested_at=[first, first])
    assert tables(repository, bucket)[ORDERS]["lake"]["loaded"] == "2026-12-22T02:17:05.123456+00:00"
    write(bucket / path.format(2), order_id=[2], _ingested_at=[first + timedelta(days=1)])
    assert tables(repository, bucket)[ORDERS]["lake"]["loaded"] is None


def test_a_table_that_was_never_written_has_no_age(repository, bucket):
    table = tables(repository, bucket)[ORDERS]
    assert (table["age"], table["unread"]) == (None, "Nothing in the lake yet.")
    assert "lake" not in table


def test_partitions_are_columns(repository, bucket):
    write(bucket / "silver/shop/orders/day=2026-01-01/part-0.parquet", order_id=[1])
    write(bucket / "silver/shop/orders/day=2026-01-02/part-0.parquet", order_id=[2])
    table = tables(repository, bucket)[ORDERS]
    assert table["lake"]["rows"] == 2
    assert {column["name"]: column.get("stored") for column in table["columns"]}["day"] == "string"


def test_many_files_leave_the_number_of_rows_unknown(repository, bucket, monkeypatch):
    for number in range(3):
        write(bucket / f"silver/shop/orders/part-{number}.parquet", order_id=[number])
    monkeypatch.setattr(object_store, "FOOTERS", 2)
    assert tables(repository, bucket)[ORDERS]["lake"]["rows"] is None


def test_a_live_table_is_read_as_delta_and_compaction_is_not_a_load(repository, bucket, monkeypatch):
    path = str(bucket / "silver/live/orders")
    for number in (1, 2, 3):
        write_deltalake(path, pa.table({"order_id": [number]}), mode="append")
    DeltaTable(path).delete("order_id = 2")
    loaded = next(iter(DeltaTable(path).history(limit=1)))["timestamp"]
    time.sleep(0.02)
    DeltaTable(path).optimize.compact()
    table = tables(repository, bucket)["silver-live-orders"]
    assert (table["lake"]["format"], table["lake"]["rows"], table["changesOnly"]) == ("delta", 2, True)
    written = lake.datetime.fromisoformat(table["lake"]["written"])
    assert round(written.timestamp() * 1000) == loaded


def test_a_live_folder_without_a_log_is_not_read(repository, bucket):
    write(bucket / "silver/live/orders/part-0.parquet", order_id=[1])
    assert tables(repository, bucket)["silver-live-orders"]["unread"] == "Nothing in the lake yet."


def test_rows_are_few_and_have_no_personal_or_unknown_column(repository, bucket):
    orders(bucket, rows=50)
    answer = client(repository, bucket).get(f"/api/lake/rows/{ORDERS}")
    body = answer.json()
    assert len(body["rows"]) == lake.MAX_ROWS
    assert [column["name"] for column in body["columns"]] == ["order_id"]
    assert body["hidden"] == 2
    assert "Secretville" not in answer.text and "new in the files" not in answer.text


def test_a_long_text_is_cut(repository, bucket):
    write(bucket / "silver/shop/orders/part-0.parquet", order_id=["x" * 10_000])
    body = client(repository, bucket).get(f"/api/lake/rows/{ORDERS}").json()
    assert len(body["rows"][0]["order_id"]) == lake.MAX_TEXT + 1


def test_a_file_that_is_too_large_is_not_downloaded(repository, bucket, monkeypatch):
    orders(bucket)
    monkeypatch.setattr(lake, "MAX_STORED_BYTES", 1)
    body = client(repository, bucket).get(f"/api/lake/rows/{ORDERS}").json()
    assert (body["rows"], "too large" in body["why"]) == ([], True)


def test_a_table_nobody_described_shows_no_row(repository, bucket):
    (repository / "analytics/tables/silver/shop/orders.yaml").unlink()
    orders(bucket)
    answer = client(repository, bucket).get(f"/api/lake/rows/{ORDERS}")
    assert answer.json()["rows"] == [] and "personal" in answer.json()["why"]
    assert "Secretville" not in answer.text


def live_orders(bucket, *deleted: bool | None, **more) -> None:
    """One row per value: whether the source deleted it."""
    numbers = list(range(1, len(deleted) + 1))
    write_deltalake(
        str(bucket / "silver/live/orders"),
        pa.table(
            {
                "order_id": numbers,
                "town": [f"Secretville {number}" for number in numbers],
                "_cdc_op": ["d" if gone else "u" for gone in deleted],
                "_deleted": pa.array(deleted, pa.bool_()),
                "_deleted_at": [f"at {number}" for number in numbers],
                **more,
            }
        ),
        mode="append",
    )


def test_a_live_table_shows_what_the_source_has_now(described_live, bucket):
    """No row that the source deleted, no personal column, and none that says how a change arrived."""
    live_orders(bucket, False, True, None)
    live_orders(bucket, True)
    portal = client(described_live, bucket)
    answer = portal.get("/api/lake/rows/silver-live-orders")
    body = answer.json()
    assert body["rows"] == [{"order_id": 1}, {"order_id": 3}]
    assert [column["name"] for column in body["columns"]] == ["order_id"]
    assert (body["hidden"], body["note"], body["why"]) == (4, lake.WITHOUT_DELETED, "")
    assert "Secretville" not in answer.text


def test_a_live_table_that_drops_deleted_rows_says_nothing_about_them(described_live, bucket):
    path = str(bucket / "silver/live/orders")
    write_deltalake(path, pa.table({"order_id": [7, 8], "town": ["Secretville"] * 2, "_cdc_op": ["c"] * 2}))
    DeltaTable(path).delete("order_id = 8")
    body = client(described_live, bucket).get("/api/lake/rows/silver-live-orders").json()
    assert (body["rows"], body["hidden"], body["note"]) == ([{"order_id": 7}], 2, "")


def test_twenty_rows_are_looked_for_behind_the_deleted_ones(described_live, bucket):
    live_orders(bucket, *[True] * 30, *[False] * 30)
    rows = client(described_live, bucket).get("/api/lake/rows/silver-live-orders").json()["rows"]
    assert [row["order_id"] for row in rows] == list(range(31, 51))


def test_when_all_rows_are_deleted_the_page_says_so(described_live, bucket):
    live_orders(bucket, True, True)
    body = client(described_live, bucket).get("/api/lake/rows/silver-live-orders").json()
    assert (body["rows"], body["why"]) == ([], lake.ONLY_DELETED)


def test_a_live_table_nobody_described_shows_no_row(repository, bucket):
    live_orders(bucket, False)
    answer = client(repository, bucket).get("/api/lake/rows/silver-live-orders")
    assert answer.json()["rows"] == [] and "personal" in answer.json()["why"]


def test_one_broken_table_does_not_hide_the_others(repository, bucket):
    orders(bucket)
    broken = bucket / "bronze/shop/orders/part-0.parquet"
    broken.parent.mkdir(parents=True)
    broken.write_text("not parquet")
    found = tables(repository, bucket)
    assert found[ORDERS]["lake"]["rows"] == 2
    bronze = next(t for t in found.values() if t["layer"] == "bronze")
    assert bronze["unread"] == "Its files cannot be read."
    assert str(bucket) not in json.dumps(bronze)


def test_a_missing_bucket_says_so(repository, tmp_path):
    found = connections({"PORTAL_LAKE_URI": str(tmp_path / "nothing")}, repository)
    content = add_connections({"tables": []}, found)
    assert away(content)["lake"] == "The bucket of the lake is not there."
