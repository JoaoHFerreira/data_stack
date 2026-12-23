"""The CLI against S3 (moto or TEST_S3_ENDPOINT), as a separate process like in a pod."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytestmark = pytest.mark.integration
TARGET = "gold/units/part-00000.parquet"
RESULTS = "quality/gold/"


def put(client, bucket, columns):
    sink = io.BytesIO()
    pq.write_table(pa.table(columns), sink)
    client.put_object(Bucket=bucket, Key="silver/sales/part-00000-a.parquet", Body=sink.getvalue())


def run_cli(bucket, endpoint, aws_env, **sections):
    """The job has no s3 block: like in the cluster, the settings come from the environment."""
    spec = {
        "version": 1,
        "inputs": {"sales": {"path": f"s3://{bucket}/silver/sales"}},
        "query": "SELECT shop, CAST(sum(units) AS BIGINT) AS units FROM sales GROUP BY shop",
        "keys": ["shop"],
        "target": {"path": f"s3://{bucket}/gold/units"},
        **sections,
    }
    plain_http = str(endpoint.startswith("http://")).lower()
    proc = subprocess.run(
        [sys.executable, "-m", "gold_duckdb", "--job-json", json.dumps(spec)],
        capture_output=True,
        text=True,
        env={**os.environ, **aws_env, "AWS_ENDPOINT_URL_S3": endpoint, "AWS_ALLOW_HTTP": plain_http},
        timeout=300,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])


def target(client, bucket):
    objects = client.list_objects_v2(Bucket=bucket, Prefix="gold/").get("Contents", [])
    assert [item["Key"] for item in objects if item["Size"]] == [TARGET]
    body = client.get_object(Bucket=bucket, Key=TARGET)["Body"].read()
    return pq.read_table(io.BytesIO(body)).select(["shop", "units"]).to_pylist()


def test_the_table_is_replaced_and_survives_a_failed_job(bucket, s3_endpoint, aws_env):
    name, client = bucket
    put(client, name, {"shop": ["a", "a"], "units": [1, 2]})
    code, result = run_cli(name, s3_endpoint, aws_env)
    assert code == 0, result
    assert target(client, name) == [{"shop": "a", "units": 3}]

    put(client, name, {"shop": ["b"], "units": [9]})
    limit = {"rules": [{"type": "range", "column": "units", "max": 5}]}
    code, result = run_cli(name, s3_endpoint, aws_env, quality=limit)
    assert (code, result["status"]) == (1, "failed")
    assert target(client, name) == [{"shop": "a", "units": 3}]

    assert run_cli(name, s3_endpoint, aws_env)[0] == 0
    assert target(client, name) == [{"shop": "b", "units": 9}]


def results(client, bucket):
    """Every file below `quality/gold`, read as one table."""
    objects = client.list_objects_v2(Bucket=bucket, Prefix=RESULTS).get("Contents", [])
    bodies = [client.get_object(Bucket=bucket, Key=item["Key"])["Body"].read() for item in objects]
    return pa.concat_tables(pq.read_table(io.BytesIO(body)) for body in bodies).to_pylist()


def test_the_results_of_the_rules_are_stored_also_when_one_stops_the_job(bucket, s3_endpoint, aws_env):
    name, client = bucket
    put(client, name, {"shop": ["a", "a"], "units": [1, 2]})
    rule = {"type": "range", "column": "units", "max": 5}

    def run_day(day):
        kept = {"path": f"s3://{name}/{RESULTS}", "run_id": day}
        return run_cli(name, s3_endpoint, aws_env, quality={"rules": [rule], "results": kept})

    assert run_day("day-1")[0] == 0
    put(client, name, {"shop": ["b"], "units": [9]})
    code, result = run_day("day-2")
    assert (code, result["status"]) == (1, "failed")
    assert target(client, name) == [{"shop": "a", "units": 3}]

    rows = {(row["run_id"], row["rule"]): row for row in results(client, name)}
    assert len(rows) == 6
    assert rows["day-1", "range:units"]["violations"] == 0
    broken = rows["day-2", "range:units"]
    assert (broken["status"], broken["violations"], broken["error"]) == ("failed", 1, result["error"])
    assert broken["target"] == result["target"] == f"s3://{name}/gold/units"

    put(client, name, {"shop": ["b"], "units": [4]})
    assert run_day("day-2")[0] == 0  # the retry takes the place of the attempt that failed
    assert {row["status"] for row in results(client, name)} == {"ok"}


def test_a_missing_bucket_is_a_runtime_error(s3_endpoint, aws_env):
    code, result = run_cli("no-such-bucket-gold", s3_endpoint, aws_env)
    assert (code, result["status"]) == (1, "error")
