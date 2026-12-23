import pytest

from silver_spark.engine_options import ENGINE, OPTIONS
from silver_spark.errors import InvalidJobError
from silver_spark.spec import parse_job

BASE = {"version": 1, "source": {"path": "/lake/bronze/a"}, "target": {"path": "/lake/silver/a"}}


def parse(**extra):
    raw = {**BASE, **extra}
    return parse_job(raw, ENGINE, OPTIONS)


def test_minimal_defaults():
    job = parse()
    assert job.target.mode == "overwrite" and job.target.compression == "snappy"
    assert job.quality.on_cast_error == "fail" and job.audit.processed_at and job.audit.keep_lineage
    assert job.deduplicate is None


def test_full_job_parses():
    job = parse(
        transform={
            "select": ["A"],
            "rename": {"A": "a"},
            "trim": True,
            "cast": {"a": {"type": "decimal(10,2)", "decimal_separator": ","}},
            "filters": ["a > 0"],
            "defaults": {"a": 0},
        },
        deduplicate={"keys": ["a"]},
        quality={
            "rules": [
                {"type": "not_null", "columns": ["a", "b"], "action": "warn"},
                {"type": "expression", "name": "pos", "expression": "a > 0"},
            ]
        },
        target={"path": "/lake/silver/a", "mode": "merge"},
        engine_options={
            "spark": {"cores": 2, "conf": {"spark.sql.shuffle.partitions": 4}},
            "duckdb": {"anything": 1},
        },
    )
    assert [r.name for r in job.quality.rules] == ["not_null:a", "not_null:b", "pos"]
    assert job.target.merge_keys == ("a",)
    assert job.engine_options["cores"] == 2
    assert job.engine_options["conf"] == {"spark.sql.shuffle.partitions": "4"}
    assert job.engine_options["driver_memory"] == "1g"


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"version": 2}, "version"),
        ({"surprise": 1}, "unknown key"),
        ({"transform": {"selec": []}}, "unknown key"),
        ({"transform": {"select": ["a"], "exclude": ["b"]}}, "together"),
        ({"transform": {"select": ["_ingested_at"]}}, "lineage"),
        ({"transform": {"lowercase": ["a"], "uppercase": ["a"]}}, "both"),
        ({"transform": {"cast": {"a": "integer"}}}, "unknown type"),
        ({"transform": {"cast": {"a": {"type": "int", "format": "%Y"}}}}, "only valid"),
        ({"transform": {"cast": {"a": {"type": "boolean", "true_values": [True]}}}}, "quote"),
        (
            {
                "transform": {
                    "cast": {"a": {"type": "double", "decimal_separator": ",", "thousands_separator": ","}}
                }
            },
            "differ",
        ),
        (
            {"quality": {"rules": [{"type": "not_null", "columns": ["a"], "action": "quarantine"}]}},
            "quarantine.path",
        ),
        ({"quality": {"rules": [{"type": "expression", "expression": "a"}]}}, "name"),
        ({"quality": {"rules": [{"type": "range", "column": "a"}]}}, "min, max"),
        (
            {
                "quality": {
                    "rules": [
                        {"type": "unique", "columns": ["a"], "name": "x"},
                        {"type": "unique", "columns": ["b"], "name": "x"},
                    ]
                }
            },
            "duplicate",
        ),
        ({"quality": {"max_rejected_ratio": 2}}, "between"),
        ({"quality": {"results": {"run_id": "r"}}}, "quality.results.path is required"),
        ({"quality": {"results": {"path": "/r", "mode": "append"}}}, "unknown key"),
        ({"quality": {"results": {"path": "/r", "run_id": 7}}}, "run_id must be a string"),
        ({"quality": {"results": {"path": "/r", "run_id": " "}}}, "must not be empty"),
        ({"quality": {"results": {"path": "/lake/silver/a/r"}}}, "different"),
        ({"quality": {"results": {"path": "/q/r"}, "quarantine": {"path": "/q"}}}, "different"),
        ({"run_log": {}}, "run_log.path is required"),
        ({"run_log": {"path": "/r", "mode": "append"}}, "unknown key"),
        ({"run_log": {"path": "/lake/silver/a/runs"}}, "different"),
        ({"run_log": {"path": "/lake/silver"}}, "different"),
        ({"run_log": {"path": "s3://lake/runs"}}, "same storage"),
        ({"target": {"path": "/lake/silver/a", "mode": "merge"}}, "merge"),
        ({"target": {"path": "/lake/silver/a", "mode": "overwrite_partitions"}}, "partition_by"),
        ({"target": {"path": "/lake/bronze/a/x"}}, "different"),
        ({"target": {"path": "/x", "s3": {"endpoint_url": "http://m:9000"}}}, "allow_http"),
        ({"target": {"path": "/x", "merge_keys": ["a"]}}, "only valid"),
        ({"engine_options": {"spark": {"cores": 0}}}, ">= 1"),
        ({"engine_options": {"spark": {"nope": 1}}}, "unknown key"),
        ({"engine_options": {"spark": {"conf": ["x"]}}}, "mapping"),
        ({"engine_options": {"flink": {}}}, "unknown key"),
        ({"audit": {"record_hash_columns": ["a"]}}, "record_hash"),
    ],
)
def test_invalid(extra, message):
    raw = {**BASE, **extra}
    with pytest.raises(InvalidJobError, match=message):
        parse_job(raw, ENGINE, OPTIONS)


def test_s3_location():
    job = parse(source={"path": "s3://lake/bronze/a/"}, target={"path": "s3://lake/silver/a"})
    assert job.source.location.path == "lake/bronze/a" and job.source.location.is_s3()


def test_run_log_block():
    assert parse(run_log={"path": "/lake/runs/"}).run_log.uri == "/lake/runs"
    assert parse(run_log=None).run_log is None


def test_results_block():
    results = parse(quality={"results": {"path": "/lake/results/", "run_id": "r1"}}).quality.results
    assert (results.location.uri, results.run_id) == ("/lake/results", "r1")
    assert parse(quality={"results": {"path": "/lake/results"}}).quality.results.run_id is None
    assert parse(quality={"results": None}).quality.results is None
