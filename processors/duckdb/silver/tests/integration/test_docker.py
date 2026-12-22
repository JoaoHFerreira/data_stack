"""End-to-end with the image (needs Docker): bronze-shaped Parquet in, silver out."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from helpers import bronze, rows

pytestmark = [pytest.mark.integration, pytest.mark.docker]
IMAGE = os.environ.get("SILVER_IMAGE", "duckdb-silver:dev")


@pytest.fixture(scope="module", autouse=True)
def image_available():
    """Skip without the image; with REQUIRE_IMAGE (``make test-image``, as in CI) fail instead."""
    if shutil.which("docker"):
        inspect = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
        if inspect.returncode == 0:
            return
    missing = pytest.fail if os.environ.get("REQUIRE_IMAGE") else pytest.skip
    missing(f"image {IMAGE} not found: run `make image` first")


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
    }
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{lake}:/data",
            IMAGE,
            "--job-json",
            json.dumps(job),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["rows_in"] == 3 and result["rows_out"] == 2 and result["rows_rejected"] == 1
    assert [r["qty"] for r in rows(lake / "silver" / "orders", ["order_id"])] == [3, 4]
