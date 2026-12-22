"""The whole run on local files: real Spark, with a DataFrame in place of the database read."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from pyspark import SparkContext
from pyspark.sql import SparkSession
from spark_bronze_it import AWS, S3, data_files, jars_dir, written_columns

from spark_bronze import runner
from spark_bronze.job import parse_job

ROWS = """
SELECT CAST(1 AS TINYINT) AS i8, CAST(2 AS SMALLINT) AS i16, 3 AS i32, 4L AS i64, CAST(1.5 AS FLOAT) AS f32,
       CAST(2.5 AS DOUBLE) AS f64, CAST(12.34 AS DECIMAL(12,2)) AS amount, true AS flag, 'ana@x.com' AS email,
       X'01' AS bin, DATE'2026-01-31' AS d, TIMESTAMP'2026-01-31 12:00:00' AS ts,
       TIMESTAMP_NTZ'2026-01-31 12:00:00' AS ts_ntz
"""


@pytest.fixture
def spark_run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SPARK_BRONZE_JARS", jars_dir())
    monkeypatch.setattr(runner, "read_source", lambda spark, _job, _password: (spark.sql(ROWS), None))

    def call(lake: Path | str, **target) -> tuple[dict, dict]:
        source = {"type": "postgres", "host": "h", "database": "d", "user": "u", "query": "SELECT 1"}
        document = {
            "version": 1,
            "source": source,
            "target": {"path": f"{lake}/t", **target},
            "engine_options": {"spark": {"cores": 1, "driver_memory": "768m"}},
            "run_log": {"path": f"{lake}/_runs/t"},
        }
        result = runner.run(parse_job(document)).as_dict()
        assert SparkSession.getActiveSession() is None
        return document, result

    yield call
    # A run has its own process, and so its own JVM: it keeps the file systems of its first target.
    SparkContext._gateway.shutdown()
    SparkContext._gateway.proc.stdin.close()
    SparkContext._gateway = SparkContext._jvm = None


def test_the_result_describes_the_file_that_was_written(spark_run, tmp_path: Path):
    _, result = spark_run(tmp_path)
    (name,) = result["files"]
    assert name == f"part-00000-{result['run_id']}.parquet"
    table = pq.read_table(tmp_path / "t" / name)
    assert result["columns"] == written_columns(table.schema)
    stamp = dt.datetime.strptime(result["ingested_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.UTC)
    assert table.column("_ingested_at").to_pylist() == [stamp]


def test_the_record_holds_the_job_and_the_result_but_no_row_value(spark_run, tmp_path: Path):
    document, result = spark_run(tmp_path, partition_by=["email"], add_metadata_columns=False)
    assert result["ingested_at"] is None
    assert {"name": "email", "type": "string"} in result["columns"]
    assert result.pop("files")[0].startswith("email=ana")
    text = (tmp_path / "_runs/t" / f"{result['run_id']}.json").read_text()
    assert json.loads(text) == {"job": document, "result": result}
    assert "ana" not in text


def test_a_record_that_cannot_be_written_does_not_fail_the_run(spark_run, tmp_path: Path, caplog):
    (tmp_path / "_runs").write_text("a file where the folder should be")
    _, result = spark_run(tmp_path)
    assert result["status"] == "ok"
    assert data_files(tmp_path / "t") == result["files"]
    assert "the run record could not be written" in caplog.text


def test_the_record_on_s3(spark_run, s3: S3, monkeypatch: pytest.MonkeyPatch):
    for name, value in AWS.items():
        monkeypatch.setenv(name, value)
    document, result = spark_run(f"s3://{s3.bucket}/logged", s3=s3.target("")["s3"])
    assert s3.keys("logged/t") == result.pop("files")
    assert s3.keys("logged/_runs/t") == [f"{result['run_id']}.json"]
    key = f"logged/_runs/t/{result['run_id']}.json"
    stored = s3.client.get_object(Bucket=s3.bucket, Key=key)["Body"].read()
    assert json.loads(stored) == {"job": document, "result": result}
