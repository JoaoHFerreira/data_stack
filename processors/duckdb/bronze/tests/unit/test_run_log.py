"""Which run, which columns, and the record of the run (spec "Result line" and "Run log")."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
import pyarrow.parquet as pq
import pytest
from botocore.stub import Stubber

from duckdb_bronze.config import S3Config, S3Location
from duckdb_bronze.storage.s3 import S3Storage
from tests.conftest import RunCli, assert_part_names, local_files, read_dataset, written_columns
from tests.unit.conftest import make_job
from tests.unit.test_runner_local import TYPES_SQL

pytestmark = pytest.mark.usefixtures("fake_source")


@pytest.mark.parametrize("query", [None, TYPES_SQL])
def test_the_result_names_the_run_and_the_columns(run_cli: RunCli, tmp_path: Path, query: str | None) -> None:
    result = run_cli(make_job(tmp_path / "t", query=query)).result
    assert result["run_id"] == assert_part_names(result["files"])
    table = pq.read_table(tmp_path / "t" / result["files"][0])
    assert result["columns"] == written_columns(table.schema)
    stamp = datetime.strptime(result["ingested_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    assert set(table.column("_ingested_at").to_pylist()) == {stamp}


def test_partition_columns_are_listed_in_their_place(run_cli: RunCli, tmp_path: Path) -> None:
    query = "SELECT 'BR' AS country, 1::INTEGER AS id"
    result = run_cli(make_job(tmp_path / "t", query=query, partition_by=["country"])).result
    assert [column["name"] for column in result["columns"]] == ["country", "id", "_ingested_at", "_source"]
    assert result["columns"][0] == {"name": "country", "type": "string"}


def test_without_metadata_columns_there_is_no_ingested_at(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli(make_job(tmp_path / "t", add_metadata_columns=False)).result
    assert result["ingested_at"] is None
    assert [column["name"] for column in result["columns"]] == ["id", "name", "bucket"]


def logged_job(tmp_path: Path, **options: Any) -> dict[str, Any]:
    job = make_job(tmp_path / "t", query="SELECT 1 AS id, 'ana@x.com' AS email", **options)
    return {**job, "run_log": {"path": str(tmp_path / "_runs/t")}}


def test_every_run_leaves_a_record(run_cli: RunCli, tmp_path: Path) -> None:
    job = logged_job(tmp_path, partition_by=["email"])
    first, second = run_cli(job).result, run_cli(job).result
    records = local_files(tmp_path / "_runs/t")
    assert records == sorted(f"{result['run_id']}.json" for result in (first, second))
    text = (tmp_path / "_runs/t" / f"{first['run_id']}.json").read_text()
    del first["files"]  # its folder is `email=ana%40x.com`
    assert json.loads(text) == {"job": job, "result": first}
    assert "ana" not in text.replace(job["source"]["query"], "")


def test_a_record_that_cannot_be_written_does_not_fail_the_run(run_cli: RunCli, tmp_path: Path) -> None:
    (tmp_path / "_runs").write_text("a file where the folder should be")
    run = run_cli(logged_job(tmp_path))
    assert (run.code, run.result["rows"]) == (0, 1)
    assert "the run record could not be written" in run.stderr
    assert read_dataset(tmp_path / "t").num_rows == 1


def test_a_failed_run_leaves_no_record(run_cli: RunCli, tmp_path: Path) -> None:
    job = logged_job(tmp_path)
    job["source"]["query"] = "SELECT error('boom')"
    assert run_cli(job).code == 1
    assert not (tmp_path / "_runs").exists()


def test_a_record_on_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    client = boto3.client("s3", region_name="us-east-1")
    storage = S3Storage(S3Location("lake", "_runs/t"), S3Config())
    monkeypatch.setattr(storage, "_client", client)
    expected = {
        "Bucket": "lake",
        "Key": "_runs/t/r.json",
        "Body": '{"á": 1}'.encode(),
        "ContentType": "application/json",
    }
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, expected)
        storage.write_text("r.json", '{"á": 1}')
        stub.assert_no_pending_responses()
