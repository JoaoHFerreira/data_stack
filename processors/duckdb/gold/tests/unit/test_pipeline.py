"""One job from silver files to the gold file, and every way it can fail."""

import datetime as dt
import hashlib
import re
from pathlib import Path

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest

from gold_duckdb import results
from helpers import gold, job, run, silver, stored

SALES = {"shop": ["a", "a", "b"], "units": [1, 2, 5]}
RESULT = [{"shop": "a", "units": 3}, {"shop": "b", "units": 5}]


@pytest.fixture
def lake(tmp_path):
    silver(tmp_path / "silver" / "sales", SALES)
    return tmp_path


def test_success_writes_one_file_and_reports(lake):
    code, result = run(job(lake))
    assert code == 0, result
    assert gold(lake) == RESULT
    assert (result["status"], result["layer"], result["rows_out"]) == ("ok", "gold", 2)
    assert result["inputs"]["sales"]["rows"] == 3
    assert result["quality"] == [
        {"rule": "not_null:shop", "action": "fail", "violations": 0},
        {"rule": "unique:shop", "action": "fail", "violations": 0},
    ]
    stamps = pq.read_table(lake / "gold" / "units").column("_gold_processed_at")
    assert stamps.type == pa.timestamp("us", tz="UTC") and len(set(stamps.to_pylist())) == 1


def test_every_run_replaces_the_table(lake):
    run(job(lake))
    silver(lake / "silver" / "sales", {"shop": ["c"], "units": [7]})
    assert run(job(lake))[0] == 0
    assert gold(lake) == [{"shop": "c", "units": 7}]


@pytest.mark.parametrize(
    ("sections", "status", "message"),
    [
        ({"query": "SELECT shop, units FROM sales"}, "failed", "unique:shop .action fail.: 2 violations"),
        ({"query": "SELECT NULL::VARCHAR AS shop"}, "failed", "not_null:shop .action fail.: 1 violation"),
        ({"query": "SELECT shop FROM sales WHERE units > 9"}, "failed", "no rows"),
        (
            {"quality": {"rules": [{"type": "range", "column": "units", "max": 4}]}},
            "failed",
            "range:units .action fail.: 1 violation",
        ),
        ({"query": "SELECT shop FROM nowhere"}, "error", "nowhere"),
        ({"query": "SELECT units FROM sales"}, "error", "returns no column shop"),
        ({"query": "SELECT shop, sum(units) AS units FROM sales GROUP BY shop"}, "error", "HUGEINT"),
        ({"query": "SELECT shop, [1] AS list FROM sales LIMIT 1"}, "error", "cast it"),
        ({"query": "SELECT shop, 1 AS _gold_processed_at FROM sales"}, "error", "this processor adds"),
        ({"query": "SELECT content AS shop FROM read_text('/etc/hostname')"}, "error", "disabled"),
    ],
)
def test_a_failed_job_leaves_the_previous_table(lake, sections, status, message):
    run(job(lake))
    before = (lake / "gold" / "units" / "part-00000.parquet").read_bytes()
    code, result = run(job(lake, **sections))
    assert (code, result["status"]) == (1, status), result
    assert re.search(message, result["error"]), result["error"]
    assert (lake / "gold" / "units" / "part-00000.parquet").read_bytes() == before
    assert gold(lake) == RESULT


def test_a_write_that_breaks_half_way_leaves_the_previous_table(lake, monkeypatch):
    run(job(lake))
    silver(lake / "silver" / "sales", {"shop": ["c"], "units": [7]})

    class FullDisk:
        def __init__(self, path):
            self.file = open(path, "wb")  # noqa: SIM115 - closed by __exit__

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.file.close()

        def write(self, content):
            self.file.write(content.to_pybytes()[:10])
            raise OSError("no space left on device")

    class BrokenFileSystem(pafs.LocalFileSystem):
        def open_output_stream(self, path):
            return FullDisk(path)

    monkeypatch.setattr("gold_duckdb.storage.pafs.LocalFileSystem", BrokenFileSystem)
    code, result = run(job(lake))
    assert (code, result["status"]) == (1, "error") and "no space left" in result["error"]
    assert gold(lake) == RESULT


LIMIT = {"type": "range", "column": "units", "max": 4}


def test_results_keep_a_row_per_rule_and_a_retry_replaces_them(lake):
    where = lake / "quality" / "gold"
    warn = [{**LIMIT, "action": "warn"}]
    code, result = run(job(lake, quality={"rules": warn, "results": {"path": str(where), "run_id": "day-1"}}))
    assert code == 0, result
    target = str(lake / "gold" / "units")
    started_at = pq.read_table(target).column("_gold_processed_at")[0].as_py()
    common = {"run_id": "day-1", "started_at": started_at, "engine": "duckdb", "target": target}
    common |= {"status": "ok", "error": None, "rows_in": None, "rows_filtered": None}
    common |= {"rows_deduplicated": None, "rows_rejected": None, "rows_quarantined": None, "rows_out": 2}
    assert stored(where) == [
        {**common, "rule": "not_null:shop", "action": "fail", "violations": 0},
        {**common, "rule": "unique:shop", "action": "fail", "violations": 0},
        {**common, "rule": "range:units", "action": "warn", "violations": 1},
    ]
    digest = hashlib.sha256(f"{target}\x1fday-1".encode()).hexdigest()
    assert [path.name for path in where.iterdir()] == [f"result-{digest[:32]}.parquet"]

    # The first attempt of day-2 is stopped by the rule, the retry passes: one result for the run.
    day_2 = {"path": str(where), "run_id": "day-2"}
    code, result = run(job(lake, quality={"rules": [LIMIT], "results": day_2}))
    assert (code, result["status"]) == (1, "failed")
    failed = [row for row in stored(where) if row["run_id"] == "day-2"]
    assert [(row["status"], row["error"]) for row in failed] == [("failed", result["error"])] * 3
    assert [row["violations"] for row in failed] == [0, 0, 1]
    assert run(job(lake, quality={"rules": warn, "results": day_2}))[0] == 0
    assert len(stored(where)) == 6 and {row["status"] for row in stored(where)} == {"ok"}


def test_the_results_have_the_columns_of_the_silver_results():
    """One query reads both layers; the silver processor has the same list, in a folder of its own."""
    silver_source = (Path(__file__).parents[3] / "silver/src/silver_duckdb/results.py").read_text()
    gold_source = Path(results.__file__).read_text()
    columns = [text.split("SCHEMA = ")[1].split("\n)\n")[0] for text in (silver_source, gold_source)]
    assert columns[0] == columns[1]
    counts = [text.split("ROW_COUNTS = ")[1].split("\n)\n")[0] for text in (silver_source, gold_source)]
    assert counts[0] == counts[1]


def test_a_result_without_rows_is_stored_as_failed(lake):
    where = lake / "results"
    query = "SELECT shop FROM sales WHERE units > 9"
    code, result = run(job(lake, query=query, quality={"results": {"path": str(where)}}))
    assert (code, result["status"]) == (1, "failed")
    rows = stored(where)
    assert {(row["status"], row["rows_out"], row["violations"]) for row in rows} == {("failed", 0, 0)}
    assert all("no rows" in row["error"] for row in rows)


def test_only_a_verdict_is_stored_and_each_process_is_a_run_of_its_own(lake):
    where = lake / "results"
    kept = {"results": {"path": str(where)}}
    code, result = run(job(lake, query="SELECT shop FROM nowhere", quality=kept))
    assert (code, result["status"]) == (1, "error") and not where.exists()
    for _ in range(2):
        assert run(job(lake, quality=kept))[0] == 0
    assert len(list(where.iterdir())) == 2


def test_results_that_cannot_be_stored(lake):
    run(job(lake))
    silver(lake / "silver" / "sales", {"shop": ["c"], "units": [7]})
    where = lake / "results"
    where.write_text("a file, where the folder should be")

    # All rules pass: the job fails like on any other write error, and the table stays as it was.
    kept = {"path": str(where)}
    code, result = run(job(lake, quality={"results": kept}))
    assert (code, result["status"]) == (1, "error") and str(where) in result["error"]
    assert gold(lake) == RESULT

    # A rule failed: that is still what the job says, first.
    code, result = run(job(lake, quality={"rules": [LIMIT], "results": kept}))
    assert (code, result["status"]) == (1, "failed")
    assert result["error"].startswith("quality gate failed: range:units (action fail): 1 violations")
    assert "; its result could not be stored: " in result["error"]
    assert result["quality"][-1]["violations"] == 1
    assert gold(lake) == RESULT


def test_warn_is_reported_and_the_table_is_written(lake):
    rules = [
        {"type": "accepted_values", "column": "shop", "values": ["a"], "action": "warn"},
        {"type": "regex", "column": "shop", "pattern": "^a$", "action": "warn"},
        {"type": "expression", "name": "few", "expression": "units < 4", "action": "warn"},
        {"type": "range", "column": "units", "min": 3, "inclusive": False, "action": "warn"},
    ]
    code, result = run(job(lake, quality={"rules": rules}))
    assert code == 0 and gold(lake) == RESULT
    assert [entry["violations"] for entry in result["quality"][2:]] == [1, 1, 1, 1]


def test_an_empty_result_can_be_allowed(lake):
    silver(lake / "silver" / "sales", {"shop": pa.array([], pa.string()), "units": pa.array([], pa.int64())})
    assert run(job(lake, quality={"allow_empty": True}))[0] == 0
    assert gold(lake) == []


def test_the_file_keeps_counts_as_integers_and_money_as_decimals(lake):
    query = """SELECT shop, count(*) AS orders, CAST(sum(units) AS BIGINT) AS units,
                      CAST(sum(units) * 1.10 AS DECIMAL(18, 2)) AS amount FROM sales GROUP BY shop"""
    assert run(job(lake, query=query))[0] == 0
    schema = pq.read_schema(lake / "gold" / "units" / "part-00000.parquet")
    assert [str(schema.field(name).type) for name in ("shop", "orders", "units", "amount")] == [
        "string", "int64", "int64", "decimal128(18, 2)",
    ]  # fmt: skip


def test_dates_in_rules_and_utc_timestamps(lake):
    query = """
        SELECT shop, DATE '2026-05-01' AS day, TIMESTAMP '2026-05-01 10:00:00' AS at
        FROM sales GROUP BY shop -- a trailing comment"""
    rules = [{"type": "range", "column": "day", "min": "2026-05-02", "action": "warn"}]
    code, result = run(job(lake, query=query, quality={"rules": rules}))
    assert code == 0, result
    assert result["quality"][-1] == {"rule": "range:day", "action": "warn", "violations": 2}
    assert gold(lake)[0]["at"] == dt.datetime(2026, 5, 1, 10, tzinfo=dt.UTC)


def test_hive_partitions_of_an_input_are_string_columns(lake):
    folder = lake / "silver" / "split"
    silver(folder / "shop=01", {"units": [1]})
    silver(folder / "shop=__HIVE_DEFAULT_PARTITION__", {"units": [4]})
    query = "SELECT shop, units FROM sales"
    spec = job(lake, inputs={"sales": {"path": str(folder)}}, query=f"{query} WHERE units = 1")
    assert run(spec)[0] == 0
    assert gold(lake) == [{"shop": "01", "units": 1}]
    code, result = run({**spec, "query": query})
    assert code == 1 and "not_null:shop" in result["error"]


def test_a_missing_input_is_an_error(lake):
    code, result = run(job(lake, inputs={"sales": {"path": str(lake / "silver" / "nothing")}}))
    assert (code, result["status"]) == (1, "error") and "no parquet files" in result["error"]


def test_a_delta_table_is_not_read_as_parquet(lake):
    (lake / "silver" / "sales" / "_delta_log").mkdir()
    (lake / "silver" / "sales" / "_delta_log" / "0.json").write_text("{}")
    code, result = run(job(lake))
    assert code == 1 and "is a Delta table" in result["error"]


def test_other_files_in_the_target_are_not_mixed_with_the_table(lake):
    silver(lake / "gold" / "units", {"shop": ["x"], "units": [1]}, name="other.parquet")
    code, result = run(job(lake))
    assert code == 1 and "other.parquet" in result["error"]


def test_an_invalid_job_exits_2(lake):
    code, result = run(job(lake, extra=1))
    assert (code, result["status"]) == (2, "invalid")
