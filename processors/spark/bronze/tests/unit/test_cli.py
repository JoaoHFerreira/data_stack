"""The command line contract: arguments, exit codes, stdout result line, stderr logs.

None of these cases reaches the JVM: they fail during validation (exit 2) or before
Spark starts (exit 1).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from spark_bronze.cli import main
from spark_bronze.columns import Column
from spark_bronze.errors import JobRuntimeError
from spark_bronze.job import parse_job
from spark_bronze.metadata import check_no_conflict, ingestion_timestamp
from spark_bronze.runner import RunResult, run

SRC = Path(__file__).resolve().parents[2] / "src"


def run_main(argv: list[str]) -> tuple[int, dict]:
    out = io.StringIO()
    code = main(argv, out=out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1, lines
    return code, json.loads(lines[0])


def test_invalid_json_is_exit_2():
    code, payload = run_main(["--job-json", "{not json"])
    assert code == 2
    assert payload == {
        "status": "error",
        "engine": "spark",
        "layer": "bronze",
        "error": "invalid_job",
        "message": payload["message"],
    }
    assert "not valid JSON" in payload["message"]


def test_unknown_key_is_exit_2(job_doc):
    code, payload = run_main(["--job-json", json.dumps(job_doc(source={"tabel": "x"}))])
    assert code == 2
    assert "source.tabel: unknown key (did you mean 'table'?)" in payload["message"]


def test_missing_job_file_is_exit_2(tmp_path):
    code, _ = run_main(["--job", str(tmp_path / "missing.yaml")])
    assert code == 2


def test_missing_password_env_is_exit_2(job_doc, monkeypatch):
    monkeypatch.delenv("SOURCE_DB_PASSWORD", raising=False)
    code, payload = run_main(["--job-json", json.dumps(job_doc())])
    assert code == 2
    assert "SOURCE_DB_PASSWORD is not set" in payload["message"]


def test_missing_jars_is_a_runtime_failure_before_spark_starts(job_doc, monkeypatch, tmp_path):
    monkeypatch.setenv("SOURCE_DB_PASSWORD", "x")
    monkeypatch.setenv("SPARK_BRONZE_JARS", str(tmp_path))
    code, payload = run_main(["--job-json", json.dumps(job_doc(target={"path": str(tmp_path / "out")}))])
    assert code == 1
    assert payload["error"] == "runtime_error"
    assert "no jars in" in payload["message"]


@pytest.mark.parametrize("argv", [[], ["--job", "a.yaml", "--job-json", "{}"], ["--jobs", "a.yaml"]])
def test_usage_errors_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(argv, out=io.StringIO())
    assert exit_info.value.code == 2
    assert "usage: spark-bronze" in capsys.readouterr().err


def test_subprocess_keeps_stdout_for_the_result_line(job_doc):
    """The real entry point: logs on stderr, exactly one JSON line on stdout."""
    document = job_doc(version=3)
    completed = subprocess.run(
        [sys.executable, "-m", "spark_bronze", "--job-json", json.dumps(document)],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=60,
    )
    assert completed.returncode == 2
    lines = completed.stdout.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["message"] == "version: must be 1, got 3"
    assert "invalid_job: version: must be 1" in completed.stderr


def test_session_start_failure_is_a_runtime_error(job_doc):
    def broken_factory(_job):
        raise RuntimeError("JAVA_HOME is not set")

    job = parse_job(job_doc(source={"password_env": ...}))
    with pytest.raises(JobRuntimeError, match="could not start Spark: JAVA_HOME is not set"):
        run(job, session_factory=broken_factory)


def test_result_line_format():
    started = dt.datetime(2025, 8, 30, 22, 17, 32, 123456, tzinfo=dt.UTC)
    result = RunResult(
        rows=891,
        target="s3://lake/bronze/commerce/orders",
        files=["part-00000-u.parquet"],
        started_at=started,
        finished_at=started + dt.timedelta(seconds=3),
        run_id="u",
        ingested_at=started,
        columns=[Column("id", "bigint"), Column("amount", "decimal(12,2)")],
    )
    assert result.as_dict() == {
        "status": "ok",
        "engine": "spark",
        "layer": "bronze",
        "rows": 891,
        "target": "s3://lake/bronze/commerce/orders",
        "files": ["part-00000-u.parquet"],
        "started_at": "2025-08-30T22:17:32Z",
        "finished_at": "2025-08-30T22:17:35Z",
        "run_id": "u",
        "ingested_at": "2025-08-30T22:17:32.123456Z",
        "columns": [{"name": "id", "type": "bigint"}, {"name": "amount", "type": "decimal(12,2)"}],
    }
    without_metadata = dataclasses.replace(result, ingested_at=None)
    assert without_metadata.as_dict()["ingested_at"] is None


def test_metadata_column_conflicts():
    check_no_conflict(["id", "ingested_at"])
    with pytest.raises(JobRuntimeError, match="already has column\\(s\\) _source"):
        check_no_conflict(["id", "_source"])


def test_ingestion_timestamp_is_utc():
    local = dt.datetime(2025, 1, 1, 9, 0, 0, 1, tzinfo=dt.timezone(dt.timedelta(hours=-3)))
    assert ingestion_timestamp(local) == dt.datetime(2025, 1, 1, 12, 0, 0, 1, tzinfo=dt.UTC)
    assert ingestion_timestamp().tzinfo == dt.UTC
