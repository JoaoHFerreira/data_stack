"""The CLI against S3 (moto or TEST_S3_ENDPOINT), as a separate process like in a pod."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from helpers import SPARK_OPTIONS, T0

pytestmark = pytest.mark.integration


def put_bronze(client, bucket, key, columns, ingested=T0):
    table = pa.table(columns)
    n = table.num_rows
    table = table.append_column("_ingested_at", pa.array([ingested] * n, pa.timestamp("us", tz="UTC")))
    table = table.append_column("_source", pa.array(["mysql://db:3306/shop/orders"] * n))
    sink = io.BytesIO()
    pq.write_table(table, sink)
    client.put_object(Bucket=bucket, Key=key, Body=sink.getvalue())


def run_cli(job, env):
    job = {**job, "engine_options": {"spark": SPARK_OPTIONS}}
    full_env = {**os.environ, **env}
    full_env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "silver_spark", "--job-json", json.dumps(job)],
        check=False,
        capture_output=True,
        text=True,
        env=full_env,
        timeout=300,
    )
    return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1]), proc.stderr


def read_s3(client, bucket, prefix):
    tables = []
    for obj in client.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", []):
        name = obj["Key"].rsplit("/", 1)[-1]
        if name.endswith(".parquet") and not name.startswith(("_", ".")):
            body = client.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
            tables.append((obj["Key"], pq.read_table(io.BytesIO(body))))
    return tables


def test_s3_overwrite_merge_quarantine(bucket, s3_endpoint, aws_env):
    name, client = bucket
    put_bronze(
        client,
        name,
        "bronze/orders/part-00000-a.parquet",
        {"OrderID": ["1", "2", "x"], "Amount": ["10.5", "20", "3"]},
    )
    s3 = {"endpoint_url": s3_endpoint, "allow_http": s3_endpoint.startswith("http://")}
    job = {
        "version": 1,
        "source": {"path": f"s3://{name}/bronze/orders", "s3": s3},
        "transform": {"snake_case": True, "cast": {"order_id": "bigint", "amount": "decimal(10,2)"}},
        "deduplicate": {"keys": ["order_id"]},
        "quality": {
            "on_cast_error": "quarantine",
            "quarantine": {"path": f"s3://{name}/quarantine/orders"},
            "results": {"path": f"s3://{name}/quality/silver", "run_id": "day-1"},
        },
        "run_log": {"path": f"s3://{name}/_runs/silver/orders"},
        "target": {"path": f"s3://{name}/silver/orders", "mode": "merge", "s3": s3},
    }
    code, result, stderr = run_cli(job, aws_env)
    assert code == 0, (result, stderr)
    assert result["rows_out"] == 2 and result["rows_quarantined"] == 1
    silver = read_s3(client, name, "silver/orders/")
    assert len(silver) == 1 and silver[0][1].num_rows == 2

    put_bronze(
        client,
        name,
        "bronze/orders/part-00000-a.parquet",
        {"OrderID": ["2", "3"], "Amount": ["21", "30"]},
        ingested=T0.replace(hour=11),
    )
    code, result, stderr = run_cli(job, aws_env)
    assert code == 0, (result, stderr)
    assert result["rows_total"] == 3
    silver = read_s3(client, name, "silver/orders/")
    assert len(silver) == 1, "old files are removed after the merge rewrite"
    merged = {r["order_id"]: str(r["amount"]) for r in silver[0][1].to_pylist()}
    assert merged == {1: "10.50", 2: "21.00", 3: "30.00"}
    quarantine = read_s3(client, name, "quarantine/orders/")
    assert len(quarantine) == 1
    assert quarantine[0][1].column("_rejection_reason").to_pylist() == ["cast_failed:order_id"]
    results = read_s3(client, name, "quality/silver/")
    assert len(results) == 1, "the same run_id: the second run replaces the result of the first"
    kept = [(r["rule"], r["violations"], r["rows_in"]) for r in results[0][1].to_pylist()]
    assert kept == [("cast_failed:order_id", 0, 2), ("cast_failed:amount", 0, 2)]
    records = client.list_objects_v2(Bucket=name, Prefix="_runs/silver/orders/")["Contents"]
    assert f"_runs/silver/orders/{result['run_id']}.json" in [r["Key"] for r in records]
    assert len(records) == 2, "a record for each run"


def test_s3_partitioned_overwrite(bucket, s3_endpoint, aws_env):
    name, client = bucket
    put_bronze(client, name, "bronze/c/country=BR/part-0.parquet", {"id": [1, 2]})
    put_bronze(client, name, "bronze/c/country=PT/part-0.parquet", {"id": [3]})
    s3 = {"endpoint_url": s3_endpoint, "allow_http": True}
    job = {
        "version": 1,
        "source": {"path": f"s3://{name}/bronze/c", "s3": s3},
        "target": {
            "path": f"s3://{name}/silver/c",
            "partition_by": ["country"],
            "compression": "zstd",
            "s3": s3,
        },
    }
    code, result, stderr = run_cli(job, aws_env)
    assert code == 0, (result, stderr)
    keys = sorted(k for k, _ in read_s3(client, name, "silver/c/"))
    assert [k.split("/")[2] for k in keys] == ["country=BR", "country=PT"]


def test_s3_nanos_and_unsigned(bucket, s3_endpoint, aws_env):
    name, client = bucket
    columns = {
        "u32": pa.array([4294967295, 1], pa.uint32()),
        "ts": pa.array([1766138400123456789, None], pa.timestamp("ns")),
    }
    put_bronze(client, name, "bronze/t/part-0.parquet", columns)
    s3 = {"endpoint_url": s3_endpoint, "allow_http": True}
    job = {
        "version": 1,
        "source": {"path": f"s3://{name}/bronze/t", "s3": s3},
        "target": {"path": f"s3://{name}/silver/t", "s3": s3},
    }
    code, result, stderr = run_cli(job, aws_env)
    assert code == 0, (result, stderr)
    [(_, table)] = read_s3(client, name, "silver/t/")
    assert table.schema.field("u32").type == pa.uint32()
    assert table.schema.field("ts").type == pa.timestamp("us", tz="UTC")
    assert table.column("u32").to_pylist() == [4294967295, 1]
    assert table.column("ts").cast(pa.int64()).to_pylist() == [1766138400123457, None]


def test_s3_missing_bucket_is_runtime_error(s3_endpoint, aws_env):
    s3 = {"endpoint_url": s3_endpoint, "allow_http": True}
    job = {
        "version": 1,
        "source": {"path": "s3://no-such-bucket-silver/x", "s3": s3},
        "target": {"path": "s3://no-such-bucket-silver/y", "s3": s3},
    }
    code, result, _ = run_cli(job, aws_env)
    assert code == 1 and result["status"] == "error"


def test_s3_two_endpoints_settings_are_per_bucket(bucket, s3_endpoint, aws_env):
    """Source and target buckets each get their own S3A settings; no keys in the job."""
    name, client = bucket
    put_bronze(client, name, "bronze/p/part-0.parquet", {"id": [1, 2, 3]})
    s3 = {"endpoint_url": s3_endpoint, "allow_http": True, "region": "us-east-1"}
    job = {
        "version": 1,
        "source": {"path": f"s3://{name}/bronze/p", "s3": s3},
        "transform": {"filters": ["id > 1"]},
        "target": {"path": f"s3://{name}/silver/p", "mode": "append", "s3": s3},
    }
    for _ in range(2):
        code, result, stderr = run_cli(job, aws_env)
        assert code == 0, (result, stderr)
    silver = read_s3(client, name, "silver/p/")
    assert sum(t.num_rows for _, t in silver) == 4
    leftovers = [
        o["Key"] for o in client.list_objects_v2(Bucket=name, Prefix="silver/p/_").get("Contents", [])
    ]
    assert leftovers == [], "the staging prefix is removed"
