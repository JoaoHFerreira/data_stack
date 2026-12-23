"""The results that duckdb-silver and duckdb-gold stored, read from MinIO with the key of the portal."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq

# The lake with the files of the engines: the same as for the lake itself.
from test_lake import ADMIN, GOLD_JOB, JOB, filesystem, lake, portal, run_engine, tables  # noqa: F401

GOLD = "gold-shop-orders-per-status"


def test_the_results_of_the_checks(portal):  # noqa: F811
    orders = tables(portal)["silver-shop-orders"]
    checks = {check["text"]: check.get("failed") for check in orders["checks"]}
    assert checks == {
        "order_id: never empty": 1,
        "status: one of new, paid": 1,
        "total: can be read as its type": 1,
    }
    run = orders["lastRun"]
    assert (run["rowsIn"], run["rejected"], run["stopped"]) == (4, 2, False)
    assert (orders["ranDays"], orders["badDays"]) == ([0], [0])
    assert tables(portal)["silver-live-items"]["noResults"]


def results_of_gold(portal):  # noqa: F811
    table = tables(portal)[GOLD]
    return {check["text"]: check.get("failed") for check in table["checks"]}, table


def test_the_results_of_a_gold_job_and_of_one_that_a_rule_stopped(portal, lake):  # noqa: F811
    checks, table = results_of_gold(portal)
    assert checks == {"status: never empty": 0, "status: never twice": 0, "orders: at most 1": 0}
    run = table["lastRun"]
    assert (run["rowsIn"], run["rejected"], run["rowsOut"], run["stopped"]) == (None, None, 2, False)
    assert (table["ranDays"], table["badDays"], "noResults" in table) == ([0], [], False)
    written = table["lake"]["written"]

    stricter = {"rules": [{"type": "range", "column": "orders", "max": 0}]}
    code, result = run_engine(lake, "gold", {**GOLD_JOB, "quality": {**GOLD_JOB["quality"], **stricter}})
    assert (code, result["status"]) == (1, "failed")
    checks, table = results_of_gold(portal)
    assert checks == {"status: never empty": 0, "status: never twice": 0, "orders: at most 1": 2}
    assert (table["lastRun"]["stopped"], table["badDays"]) == (True, [0])
    assert table["lake"]["written"] == written, "the table is the one of the run before"


def test_a_day_without_a_run_is_not_a_day_that_passed(portal, lake):  # noqa: F811
    fs = filesystem(lake, ADMIN)
    listed = fs.get_file_info(pafs.FileSelector("lake/quality/silver"))
    result = pq.read_table(listed[0].path, filesystem=fs, partitioning=None)
    clean = result.set_column(
        result.schema.get_field_index("violations"), "violations", pa.array([0] * result.num_rows, pa.int64())
    )
    when = datetime.now(UTC) - timedelta(days=3)
    clean = clean.set_column(
        clean.schema.get_field_index("started_at"),
        "started_at",
        pa.array([when] * result.num_rows, result.schema.field("started_at").type),
    )
    pq.write_table(clean, "lake/quality/silver/result-earlier.parquet", filesystem=fs)
    orders = tables(portal)["silver-shop-orders"]
    assert (orders["ranDays"], orders["badDays"]) == ([0, 3], [0])
    fs.delete_file("lake/quality/silver/result-earlier.parquet")


def test_a_gold_run_that_found_no_rows_says_why_it_stopped(portal, lake):  # noqa: F811
    nothing = {**GOLD_JOB, "query": GOLD_JOB["query"].replace("FROM orders", "FROM orders WHERE false")}
    code, result = run_engine(lake, "gold", nothing)
    assert (code, result["status"]) == (1, "failed")
    checks, table = results_of_gold(portal)
    assert set(checks.values()) == {0}, "no rule is broken: only the run itself says that it was stopped"
    run = table["lastRun"]
    assert (run["rowsOut"], run["stopped"], run.get("why")) == (0, True, "no rows")
    assert (table["badDays"], table.get("stoppedDays")) == ([0], [0])


def test_a_silver_run_that_a_limit_or_a_rule_stopped(portal, lake):  # noqa: F811
    def stopped(quality):
        code, result = run_engine(lake, "silver", {**JOB, "quality": {**JOB["quality"], **quality}})
        assert (code, result["status"]) == (1, "failed"), result
        return tables(portal)["silver-shop-orders"]["lastRun"]

    limited = stopped({"max_rejected_rows": 0})
    assert (limited["rejected"], limited["stopped"], limited.get("why")) == (2, True, "limit")
    failing = [{"type": "not_null", "columns": ["order_id"], "action": "fail"}]
    assert stopped({"rules": failing}).get("why") == "check"
