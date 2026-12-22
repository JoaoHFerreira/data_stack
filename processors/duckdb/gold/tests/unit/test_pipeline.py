"""One job from silver files to the gold file, and every way it can fail."""

import datetime as dt
import re

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest

from helpers import gold, job, run, silver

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
