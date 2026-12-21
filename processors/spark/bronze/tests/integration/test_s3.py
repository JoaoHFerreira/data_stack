"""PostgreSQL -> S3 (moto or TEST_S3_ENDPOINT): the three modes on an object store."""

from __future__ import annotations

from pathlib import Path

import pytest
from spark_bronze_it import S3, Database, run_cli


@pytest.fixture(scope="module")
def pg_orders(pg: Database) -> Database:
    pg.execute(
        """CREATE TABLE public.orders AS
            SELECT g AS id, (ARRAY['new','paid','shipped'])[1 + g % 3] AS status, g * 1.5 AS total
            FROM generate_series(1, 300) AS g"""
    )
    return pg


def test_overwrite_append_error_if_exists_on_s3(pg_orders: Database, s3: S3, cli, tmp_path: Path):
    prefix = "bronze/sales/orders"
    job = {"source": pg_orders.source(table="public.orders"), "target": s3.target(prefix)}

    first = cli(job).payload
    assert first["target"] == f"s3://{s3.bucket}/{prefix}"
    assert s3.keys(prefix) == first["files"]

    second = cli(job).payload
    assert s3.keys(prefix) == second["files"] != first["files"]
    assert s3.read_table(prefix, tmp_path).num_rows == 300

    appended = cli({**job, "target": s3.target(prefix, mode="append")}).payload
    assert s3.keys(prefix) == sorted(second["files"] + appended["files"])
    assert s3.read_table(prefix, tmp_path).num_rows == 600

    refused = run_cli({**job, "target": s3.target(prefix, mode="error_if_exists")})
    assert refused.code == 1
    assert "already holds 2 file(s)" in refused.payload["message"]


def test_partitioned_overwrite_on_s3(pg_orders: Database, s3: S3, cli, tmp_path: Path):
    prefix = "bronze/sales/orders_by_status"
    job = {
        "source": pg_orders.source(table="public.orders"),
        "target": s3.target(prefix, partition_by=["status"]),
    }
    cli(job)
    assert {key.split("/")[0] for key in s3.keys(prefix)} == {"status=new", "status=paid", "status=shipped"}

    narrowed = {**job, "source": pg_orders.source(query="SELECT * FROM public.orders WHERE status = 'paid'")}
    result = cli(narrowed).payload
    assert [key for key in s3.keys(prefix) if key.endswith(".parquet")] == result["files"]
    assert s3.read_table(prefix, tmp_path).num_rows == 100
