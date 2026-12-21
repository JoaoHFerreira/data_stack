"""End-to-end with the image (needs Docker): bronze-shaped Parquet in, silver out."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from helpers import SPARK_OPTIONS, bronze, rows

from .test_s3 import put_bronze, read_s3

pytestmark = [pytest.mark.integration, pytest.mark.docker]
IMAGE = os.environ.get("SPARK_SILVER_IMAGE", "spark-silver:dev")


def _image_available():
    if not shutil.which("docker"):
        return False
    return (
        subprocess.run(["docker", "image", "inspect", IMAGE], check=False, capture_output=True).returncode
        == 0
    )


@pytest.mark.skipif(not _image_available(), reason=f"image {IMAGE} not built (make image)")
def test_image_end_to_end(tmp_path):
    lake = tmp_path / "lake"
    bronze(
        lake / "bronze" / "orders" / "ingest_date=2026-12-19",
        {"OrderID": ["1", "2", "2"], "Qty": ["3", "4", "x"]},
    )
    os.chmod(tmp_path, 0o777)
    for path in [lake, *lake.rglob("*")]:
        os.chmod(path, 0o777)
    job = {
        "version": 1,
        "source": {"path": "/data/bronze/orders", "where": "ingest_date = '2026-12-19'"},
        "transform": {
            "snake_case": True,
            "cast": {"order_id": "bigint", "qty": "int", "ingest_date": "date"},
        },
        "deduplicate": {"keys": ["order_id"]},
        "quality": {"on_cast_error": "drop"},
        "audit": {"record_hash": True},
        "target": {"path": "/data/silver/orders", "partition_by": ["ingest_date"]},
        "engine_options": {"spark": SPARK_OPTIONS},
    }
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--memory",
            "2g",
            "-v",
            f"{lake}:/data",
            IMAGE,
            "--job-json",
            json.dumps(job),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["rows_in"] == 3 and result["rows_out"] == 2 and result["rows_rejected"] == 1
    assert [r["qty"] for r in rows(lake / "silver" / "orders", ["order_id"])] == [3, 4]


@pytest.mark.skipif(not _image_available(), reason=f"image {IMAGE} not built (make image)")
def test_image_s3_end_to_end(bucket, s3_endpoint, aws_env):
    """The image against S3 with credentials from the environment only (as with MinIO / CI)."""
    name, client = bucket
    put_bronze(client, name, "bronze/o/part-0.parquet", {"OrderID": ["1", "2", "x"]})
    s3 = {"endpoint_url": s3_endpoint, "allow_http": s3_endpoint.startswith("http://")}
    job = {
        "version": 1,
        "source": {"path": f"s3://{name}/bronze/o", "s3": s3},
        "transform": {"snake_case": True, "cast": {"order_id": "bigint"}},
        "quality": {"on_cast_error": "quarantine", "quarantine": {"path": f"s3://{name}/quarantine/o"}},
        "target": {"path": f"s3://{name}/silver/o", "mode": "merge", "merge_keys": ["order_id"], "s3": s3},
        "engine_options": {"spark": SPARK_OPTIONS},
    }
    env = []
    for key, value in aws_env.items():
        env += ["-e", f"{key}={value}"]
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "host",
            "--memory",
            "2g",
            *env,
            IMAGE,
            "--job-json",
            json.dumps(job),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["rows_out"] == 2 and result["rows_quarantined"] == 1
    assert sum(t.num_rows for _, t in read_s3(client, name, "silver/o/")) == 2
