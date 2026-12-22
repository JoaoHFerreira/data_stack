"""CLI contract: arguments, exit codes, stderr logs, last stdout line = JSON result."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import RunCli, assert_part_names
from tests.unit.conftest import make_job

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def test_success_prints_the_result_as_the_last_stdout_line(
    run_cli: RunCli, fake_source: None, tmp_path: Path
) -> None:
    run = run_cli(make_job(tmp_path / "out"))
    assert run.code == 0, run.stderr
    assert len(run.stdout.strip().splitlines()) == 1  # nothing else on stdout
    result = run.result
    assert set(result) == {
        "status",
        "engine",
        "layer",
        "rows",
        "target",
        "files",
        "started_at",
        "finished_at",
        "run_id",
        "ingested_at",
        "columns",
    }
    assert (result["status"], result["engine"], result["layer"]) == ("ok", "duckdb", "bronze")
    assert result["rows"] == 10
    assert result["target"] == str(tmp_path / "out")
    assert ISO.match(result["started_at"]) and ISO.match(result["finished_at"])
    assert result["started_at"] <= result["finished_at"]
    assert_part_names(result["files"])
    assert all((tmp_path / "out" / f).is_file() for f in result["files"])
    assert "INFO" in run.stderr  # logs go to stderr


def test_job_file_argument(run_cli: RunCli, fake_source: None, tmp_path: Path) -> None:
    path = tmp_path / "job.json"
    path.write_text(json.dumps(make_job(tmp_path / "out")))
    run = run_cli(args=["--job", str(path)])
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 10


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--job", "a.yaml", "--job-json", "{}"],
        ["--job-json"],
        ["--unknown"],
    ],
)
def test_bad_command_lines_exit_2(run_cli: RunCli, args: list[str]) -> None:
    run = run_cli(args=args)
    assert run.code == 2
    assert run.stdout == ""
    assert "command line" in run.stderr


def test_invalid_job_exits_2_without_touching_anything(run_cli: RunCli, tmp_path: Path) -> None:
    job = make_job(tmp_path / "out")
    job["source"]["host"] = "db.invalid"  # never contacted: validation comes first
    job["target"]["mode"] = "replace"
    run = run_cli(job)
    assert run.code == 2
    assert run.stdout == ""
    assert "target.mode" in run.stderr
    assert not (tmp_path / "out").exists()


def test_missing_job_file_exits_2(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(args=["--job", str(tmp_path / "missing.yaml")])
    assert run.code == 2


def test_unset_password_env_exits_1(
    run_cli: RunCli, fake_source: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BRONZE_TEST_UNSET", raising=False)
    job = make_job(tmp_path / "out")
    job["source"]["password_env"] = "BRONZE_TEST_UNSET"
    run = run_cli(job)
    assert run.code == 1
    assert "BRONZE_TEST_UNSET" in run.stderr
    assert run.stdout == ""


def test_runtime_failure_exits_1_and_prints_no_result(
    run_cli: RunCli, fake_source: None, tmp_path: Path
) -> None:
    run = run_cli(make_job(tmp_path / "out", query="SELECT * FROM no_such_table"))
    assert run.code == 1
    assert run.stdout == ""
    assert "no_such_table" in run.stderr


def test_password_is_redacted_from_errors(
    run_cli: RunCli, fake_source: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRONZE_TEST_PASSWORD", "s3cr3t-value")
    job = make_job(tmp_path / "out", query='SELECT * FROM "s3cr3t-value"')
    job["source"]["password_env"] = "BRONZE_TEST_PASSWORD"
    run = run_cli(job)
    assert run.code == 1
    assert "s3cr3t-value" not in run.stderr
    assert "***" in run.stderr


def test_real_process_exit_codes(tmp_path: Path) -> None:
    """The installed entry point (python -m) returns the same codes."""
    bad = subprocess.run(
        [sys.executable, "-m", "duckdb_bronze", "--job-json", '{"version": 1}'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2
    assert bad.stdout == ""
    version = subprocess.run(
        [sys.executable, "-m", "duckdb_bronze", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert version.returncode == 0
    assert "duckdb-bronze" in version.stdout
