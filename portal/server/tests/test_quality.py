"""Quality results: files with the columns of processors/SILVER_JOB_SPEC.md, "Stored results"."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.quality import connect

ORDERS = "silver-shop-orders"
TARGET = "s3://lake/silver/shop/orders"


def result(folder, name, days_ago=0, **changed):
    folder.mkdir(parents=True, exist_ok=True)
    when = datetime.now(UTC) - timedelta(days=days_ago)
    row = {
        "started_at": when,
        "target": TARGET,
        "status": "ok",
        "rule": "not_null:order_id",
        "action": "quarantine",
        "violations": 0,
        "rows_in": 10,
        **changed,
    }
    row["rows_rejected"] = row["violations"]
    pq.write_table(pa.Table.from_pylist([row]), folder / f"result-{name}.parquet")


@pytest.fixture
def results(tmp_path):
    return tmp_path / "bucket/quality/silver"


def read(repository, results):
    found = connect({"PORTAL_LAKE_URI": str(results.parents[1])}, repository)
    content = add_connections(read_catalog(repository), [found])
    return content, {table["id"]: table for table in content["tables"]}


def test_without_the_lake_quality_is_not_connected(repository):
    assert connect({}, repository) is None


def test_days_with_no_run_bad_runs_and_good_runs_are_told_apart(repository, results):
    result(results, "a", days_ago=3, violations=2)
    result(results, "b", days_ago=1)
    result(results, "c")
    result(results, "old", days_ago=40, violations=5)
    result(results, "other", target="s3://lake/silver/shop/another", violations=5)
    orders = read(repository, results)[1][ORDERS]
    assert (orders["ranDays"], orders["badDays"]) == ([0, 1, 3], [3])
    check = orders["checks"][0]
    assert (check["text"], check["failed"], check["aside"]) == ("order_id: never empty", 0, True)
    assert (orders["lastRun"]["rowsIn"], orders["lastRun"]["rejected"]) == (10, 0)


def test_the_last_run_is_the_one_shown_and_a_stopped_run_is_a_bad_day(repository, results):
    result(results, "first", days_ago=2)
    result(results, "last", days_ago=0, violations=3, status="failed")
    orders = read(repository, results)[1][ORDERS]
    assert orders["checks"][0]["failed"] == 3
    assert (orders["lastRun"]["stopped"], orders["badDays"]) == (True, [0])


def test_without_a_result_nothing_passed(repository, results):
    results.mkdir(parents=True)
    content, tables = read(repository, results)
    assert content["connected"] == ["files", "quality"]
    orders = tables[ORDERS]
    assert (orders["ranDays"], orders["badDays"]) == ([], [])
    assert "failed" not in orders["checks"][0] and "lastRun" not in orders


def test_live_and_gold_tables_say_that_they_have_none(repository, results):
    results.mkdir(parents=True)
    tables = read(repository, results)[1]
    assert "live" in tables["silver-live-orders"]["noResults"]
    assert "Gold" in tables["gold-shop-orders-per-town"]["noResults"]


def test_a_file_that_cannot_be_read_makes_quality_away_without_a_path(repository, results):
    results.mkdir(parents=True)
    (results / "result-x.parquet").write_text("not parquet")
    content = read(repository, results)[0]
    assert content["away"] == {"quality": "The lake does not answer."}
