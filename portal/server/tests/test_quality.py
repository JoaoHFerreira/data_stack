"""Quality results: files as in processors/SILVER_JOB_SPEC.md and GOLD_JOB_SPEC.md, "Stored results"."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.quality import connect

ORDERS = "silver-shop-orders"
TARGET = "s3://lake/silver/shop/orders"
TOWNS = "gold-shop-orders-per-town"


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
    row["rows_out"] = row["rows_in"] - row["rows_rejected"]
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
    assert answered(content) == ["files", "quality"]
    orders = tables[ORDERS]
    assert (orders["ranDays"], orders["badDays"]) == ([], [])
    assert "failed" not in orders["checks"][0] and "lastRun" not in orders


LIVE = "silver-live-orders"


def live_result(results, *found, status="ok", days_ago=0):
    """What quality/ stores of one night: (rule, action, violations). It counts no other rows."""
    folder = results.parent / "live"
    folder.mkdir(parents=True, exist_ok=True)
    run = {"started_at": datetime.now(UTC) - timedelta(days=days_ago), "status": status}
    run |= {
        "target": "s3://lake/silver/live/orders",
        "rows_in": None,
        "rows_rejected": None,
        "rows_out": None,
    }
    rows = [{**run, "rule": rule, "action": action, "violations": broken} for rule, action, broken in found]
    table = pa.Table.from_pylist(rows)
    for name in ("rows_in", "rows_rejected", "rows_out"):
        table = table.set_column(table.schema.get_field_index(name), name, pa.nulls(len(rows), pa.int64()))
    pq.write_table(table, folder / f"result-live-{days_ago}.parquet")


GOOD = (("not_null:order_id", "fail", 0), ("unique:order_id", "fail", 0))


def test_a_live_table_that_nothing_checks_says_so(repository, results):
    results.mkdir(parents=True)
    stock = read(repository, results)[1]["silver-live-stock"]
    assert (stock["checks"], stock["checksStored"]) == ([], False)
    assert stock["noResults"]


def test_checks_that_cannot_be_read_are_not_no_checks(repository, results):
    live_result(results, *GOOD)
    (repository / "quality/tables/live.yml").write_text("sources: [{name: live}]")
    found = read(repository, results)[1]
    for table in (found[LIVE], found["silver-live-stock"]):
        assert table["checksUnread"] is True
        assert "could not be read" in table["noResults"]
    assert "checksUnread" not in found["silver-shop-orders"]


def test_a_warning_on_a_live_table_has_its_number_and_reason_and_is_no_error(repository, results):
    live_result(results, *GOOD, ("orders_have_stock", "warn", 2))
    orders = read(repository, results)[1][LIVE]
    assert [(check["text"], check["failed"], check.get("reason")) for check in orders["checks"]] == [
        ("order_id: never empty", 0, None),
        ("order_id: never twice", 0, None),
        ("Each order is in stock", 2, "Some are expected."),
    ]
    run = orders["lastRun"]
    assert (run["beside"], run["error"], run["stopped"]) == (True, False, False)
    assert (orders["ranDays"], orders["badDays"], orders["warnDays"]) == ([0], [], [0])
    assert [check.get("warning", False) for check in orders["checks"]] == [False, False, True]


def test_an_error_on_a_live_table_stopped_nothing(repository, results):
    live_result(results, *GOOD, days_ago=1)
    live_result(results, GOOD[0], ("unique:order_id", "fail", 2), status="failed")
    orders = read(repository, results)[1][LIVE]
    run = orders["lastRun"]
    assert (run["error"], run["stopped"], run.get("why")) == (True, False, None)
    assert (orders["ranDays"], orders["badDays"], orders["stoppedDays"]) == ([0, 1], [0], [])
    assert orders["warnDays"] == []


def test_a_live_table_without_a_result_did_not_pass(repository, results):
    results.mkdir(parents=True)
    orders = read(repository, results)[1][LIVE]
    assert orders["ranDays"] == [] and "lastRun" not in orders
    assert len(orders["checks"]) == 3
    assert not any("failed" in check for check in orders["checks"])


def gold_result(results, *found, status="ok", rows_out=3):
    """The rows of one run of the gold job: (rule, violations)."""
    folder = results.parent / "gold"
    folder.mkdir(parents=True, exist_ok=True)
    run = {"started_at": datetime.now(UTC), "target": "s3://lake/gold/shop/orders_per_town", "status": status}
    counts = {"rows_in": None, "rows_rejected": None, "rows_out": rows_out}
    rows = [{**run, **counts, "rule": rule, "action": "fail", "violations": broken} for rule, broken in found]
    pq.write_table(pa.Table.from_pylist(rows), folder / "result-gold.parquet")


def test_a_gold_table_shows_the_result_of_the_checks_on_its_keys(repository, results):
    gold_result(results, ("not_null:town", 0), ("unique:town", 2), status="failed")
    town = read(repository, results)[1][TOWNS]
    assert [(check["text"], check["failed"], check["aside"]) for check in town["checks"]] == [
        ("town: never empty", 0, False),
        ("town: never twice", 2, False),
    ]
    assert (town["ranDays"], town["badDays"], "noResults" in town) == ([0], [0], False)
    run = town["lastRun"]
    assert (run["rowsIn"], run["rejected"], run["rowsOut"], run["stopped"]) == (None, None, 3, True)


def test_a_gold_table_without_rows_is_a_bad_day_although_no_row_broke_a_rule(repository, results):
    gold_result(results, ("not_null:town", 0), ("unique:town", 0), status="failed", rows_out=0)
    town = read(repository, results)[1][TOWNS]
    assert (town["badDays"], town["lastRun"]["rowsOut"], town["lastRun"]["stopped"]) == ([0], 0, True)


@pytest.mark.parametrize(
    ("found", "rows_out", "why"),
    [
        ((("not_null:town", 0), ("unique:town", 0)), 0, "no rows"),
        ((("not_null:town", 0), ("unique:town", 2)), 3, "check"),
        # Stopped, with rows and without a broken rule: the result does not show what did it.
        ((("unique:town", 0),), 3, None),
    ],
)
def test_why_a_gold_run_was_stopped(repository, results, found, rows_out, why):
    gold_result(results, *found, status="failed", rows_out=rows_out)
    town = read(repository, results)[1][TOWNS]
    assert (town["lastRun"].get("why"), town["stoppedDays"]) == (why, [0])


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"violations": 3}, "limit"),
        ({"violations": 3, "action": "fail"}, "check"),
        # Never "no rows" for silver: every row can be rejected, and the run did find them.
        ({"violations": 10}, "limit"),
        ({}, None),
    ],
)
def test_why_a_silver_run_was_stopped(repository, results, changed, why):
    result(results, "a", status="failed", **changed)
    assert read(repository, results)[1][ORDERS]["lastRun"].get("why") == why


def test_a_run_that_was_not_stopped_has_no_reason_for_it(repository, results):
    gold_result(results, ("unique:town", 0), rows_out=0)
    town = read(repository, results)[1][TOWNS]
    assert (town["stoppedDays"], "why" in town["lastRun"]) == ([], False)


def test_the_folder_of_one_layer_and_other_files_in_the_folder(repository, results):
    result(results, "a")
    gold_result(results, ("unique:town", 0))
    (results.parent / "columns").mkdir()
    pq.write_table(pa.table({"column": ["new"]}), results.parent / "columns/report.parquet")
    lake = {"PORTAL_LAKE_URI": str(results.parents[1])}
    assert "lastRun" in read(repository, results)[1][TOWNS]
    # The address that this setting had before gold tables had results.
    found = connect({**lake, "PORTAL_QUALITY_URI": str(results)}, repository)
    tables = {t["id"]: t for t in add_connections(read_catalog(repository), [found])["tables"]}
    assert "lastRun" in tables[ORDERS] and "lastRun" not in tables[TOWNS]


def test_a_file_that_cannot_be_read_makes_quality_away_without_a_path(repository, results):
    results.mkdir(parents=True)
    (results / "result-x.parquet").write_text("not parquet")
    content = read(repository, results)[0]
    assert away(content) == {"quality": "The lake does not answer."}
