"""PostgreSQL -> Parquet on S3 (moto, or the endpoint in TEST_S3_ENDPOINT) through httpfs."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tests.conftest import RunCli, assert_part_names
from tests.integration.conftest import S3


@pytest.fixture(scope="module", autouse=True)
def seeded(pg: psycopg.Connection[Any]) -> None:
    pg.execute(
        """
        DROP TABLE IF EXISTS public.events;
        CREATE TABLE public.events (
            id bigint, country char(2), amount numeric(10, 2), at timestamptz
        );
        INSERT INTO public.events
            SELECT g, CASE g % 3 WHEN 0 THEN 'BR' WHEN 1 THEN 'US' ELSE NULL END,
                   g / 100.0, timestamptz '2024-01-01 00:00:00+00' + g * interval '1 minute'
            FROM generate_series(1, 5000) g;
        DROP TABLE IF EXISTS public.no_events;
        CREATE TABLE public.no_events (id bigint);
        """
    )


def read_s3(s3: S3, prefix: str) -> pa.Table:
    """Read every visible Parquet object under ``prefix`` (like a reader: skip '_' and '.')."""
    tables = []
    for key in s3.keys(prefix + "/"):
        relative = key[len(prefix) + 1 :]
        if any(part.startswith(("_", ".")) for part in relative.split("/")):
            continue
        body = s3.client.get_object(Bucket=s3.bucket, Key=key)["Body"].read()
        tables.append(pq.read_table(io.BytesIO(body)))
    return pa.concat_tables(tables) if tables else pa.table({})


def s3_job(pg_job: Any, s3: S3, prefix: str, **target: Any) -> Any:
    table = target.pop("table", "public.events")
    return pg_job(s3.path(prefix), table=table, s3=s3.options, **target)


def test_overwrite_partitioned_dataset_on_s3(run_cli: RunCli, pg_job: Any, s3: S3) -> None:
    prefix = "bronze/sales/events"
    s3.client.put_object(Bucket=s3.bucket, Key=f"{prefix}/country=XX/part-00000-old.parquet", Body=b"old")
    s3.client.put_object(Bucket=s3.bucket, Key=f"{prefix}/_staging-crashed/x.parquet", Body=b"old")
    s3.client.put_object(Bucket=s3.bucket, Key=f"{prefix}_v2/keep.parquet", Body=b"sibling")
    run = run_cli(s3_job(pg_job, s3, prefix, partition_by=["country"]))
    assert run.code == 0, run.stderr
    files = run.result["files"]
    assert_part_names(files)
    assert run.result["target"] == s3.path(prefix)
    assert s3.keys(prefix + "/") == sorted(f"{prefix}/{f}" for f in files)  # only this run's files
    assert s3.keys(f"{prefix}_v2/") == [f"{prefix}_v2/keep.parquet"]  # prefix boundary respected
    assert {f.split("/")[0] for f in files} == {
        "country=BR",
        "country=US",
        "country=__HIVE_DEFAULT_PARTITION__",
    }
    table = read_s3(s3, prefix)
    assert table.num_rows == 5000
    assert table.schema.field("amount").type == pa.decimal128(10, 2)
    assert table.schema.field("at").type == pa.timestamp("us", tz="UTC")


def test_append_and_error_if_exists_on_s3(run_cli: RunCli, pg_job: Any, s3: S3) -> None:
    prefix = "bronze/sales/events_append"
    first = run_cli(s3_job(pg_job, s3, prefix, mode="error_if_exists", compression="zstd"))
    assert first.code == 0, first.stderr
    second = run_cli(s3_job(pg_job, s3, prefix, mode="append"))
    assert second.code == 0, second.stderr
    expected = sorted(f"{prefix}/{f}" for f in first.result["files"] + second.result["files"])
    assert s3.keys(prefix + "/") == expected
    assert read_s3(s3, prefix).num_rows == 10000
    refused = run_cli(s3_job(pg_job, s3, prefix, mode="error_if_exists"))
    assert refused.code == 1
    assert "already holds 2 file(s)" in refused.stderr
    assert s3.keys(prefix + "/") == expected


def test_split_files_on_s3(run_cli: RunCli, pg_job: Any, s3: S3) -> None:
    prefix = "bronze/sales/events_split"
    options = {"row_group_size": 2048, "row_groups_per_file": 1}
    run = run_cli(s3_job(pg_job, s3, prefix, duckdb=options))
    assert run.code == 0, run.stderr
    assert len(run.result["files"]) == 3
    assert read_s3(s3, prefix).num_rows == 5000


def test_empty_table_on_s3(run_cli: RunCli, pg_job: Any, s3: S3) -> None:
    prefix = "bronze/sales/no_events"
    run = run_cli(s3_job(pg_job, s3, prefix, table="public.no_events"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 0
    assert len(run.result["files"]) == 1
    assert read_s3(s3, prefix).num_rows == 0


def test_missing_bucket_fails(run_cli: RunCli, pg_job: Any, s3: S3) -> None:
    job = pg_job("s3://duckdb-bronze-no-such-bucket/x", table="public.events", s3=s3.options)
    run = run_cli(job)
    assert run.code == 1
    assert "NoSuchBucket" in run.stderr or "does not exist" in run.stderr


def test_local_and_s3_files_are_identical(run_cli: RunCli, pg_job: Any, s3: S3, tmp_path: Path) -> None:
    prefix = "bronze/sales/events_same"
    query = "SELECT * FROM public.events ORDER BY id"
    local = run_cli(pg_job(tmp_path / "l", query=query, add_metadata_columns=False))
    remote = run_cli(pg_job(s3.path(prefix), query=query, s3=s3.options, add_metadata_columns=False))
    assert local.code == remote.code == 0
    local_table = pq.read_table(tmp_path / "l" / local.result["files"][0])
    assert read_s3(s3, prefix).equals(local_table)


def test_run_record_on_s3(run_cli: RunCli, pg_job: Any, s3: S3) -> None:
    job = s3_job(pg_job, s3, "bronze/sales/logged") | {"run_log": {"path": s3.path("_runs/logged")}}
    run = run_cli(job)
    assert run.code == 0, run.stderr
    key = f"_runs/logged/{run.result['run_id']}.json"
    assert s3.keys("_runs/logged/") == [key]
    stored = s3.client.get_object(Bucket=s3.bucket, Key=key)["Body"].read()
    assert json.loads(stored)["job"] == job
