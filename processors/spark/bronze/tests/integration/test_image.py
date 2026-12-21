"""End to end with the built image (``make image`` then ``make test-image``).

The container runs with ``--network host`` so it reaches the test databases and S3 the
same way the other integration tests do.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
from spark_bronze_it import AWS, PASSWORD_ENV, PG, S3, Database

IMAGE = os.environ.get("SPARK_BRONZE_IMAGE", "spark-bronze:dev")

pytestmark = pytest.mark.docker


@pytest.fixture(scope="module", autouse=True)
def image_available() -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    if (
        subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode
        != 0
    ):
        pytest.fail(f"image {IMAGE} not found: run `make image` first")


def docker_run(job: dict[str, Any], volume: Path | None = None) -> tuple[int, dict[str, Any], str]:
    command = ["docker", "run", "--rm", "--network", "host", "-e", f"{PASSWORD_ENV}={PG.password}"]
    for name, value in AWS.items():
        command += ["-e", f"{name}={value}"]
    if volume is not None:
        volume.mkdir(parents=True, exist_ok=True)
        volume.chmod(0o777)  # the image runs as uid 10001
        command += ["-v", f"{volume}:/lake"]
    command += [IMAGE, "--job-json", json.dumps({"version": 1, **job})]
    completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=600)
    lines = completed.stdout.splitlines()
    assert len(lines) == 1, f"stdout: {completed.stdout!r}\nstderr: {completed.stderr[-3000:]}"
    return completed.returncode, json.loads(lines[0]), completed.stderr


@pytest.fixture(scope="module")
def tables(pg: Database, mysql: Database) -> tuple[Database, Database]:
    pg.execute(
        "CREATE TABLE image_orders AS SELECT g AS id, now() AS at, g * 0.5 AS v "
        "FROM generate_series(1, 200) g"
    )
    mysql.execute("CREATE TABLE image_orders (id int PRIMARY KEY, flag tinyint(1), at datetime(6))")
    mysql.execute("INSERT INTO image_orders VALUES (1, 1, '2024-01-01 10:00:00'), (2, 0, NULL)")
    return pg, mysql


def test_image_postgres_to_local_volume(tables, tmp_path: Path):
    pg, _ = tables
    job = {
        "source": pg.source(table="image_orders"),
        "target": {"path": "/lake/orders"},
        "engine_options": {"spark": {"cores": 2, "partition_column": "id", "num_partitions": 2}},
    }
    code, payload, stderr = docker_run(job, tmp_path / "lake")
    assert code == 0, stderr[-3000:]
    assert payload["rows"] == 200 and len(payload["files"]) == 2
    table = pq.read_table(tmp_path / "lake" / "orders")
    assert table.num_rows == 200


def test_image_mysql_to_s3(tables, s3: S3, tmp_path: Path):
    _, mysql = tables
    job = {"source": mysql.source(table="image_orders"), "target": s3.target("image/mysql_orders")}
    code, payload, stderr = docker_run(job)
    assert code == 0, stderr[-3000:]
    assert payload["rows"] == 2
    assert [k for k in s3.keys("image/mysql_orders") if k.endswith(".parquet")] == payload["files"]
    assert s3.read_table("image/mysql_orders", tmp_path).column("flag").to_pylist() in (
        [True, False],
        [False, True],
    )


def test_image_invalid_job_is_exit_2():
    code, payload, _ = docker_run({"source": {"type": "oracle"}, "target": {"path": "/lake/x"}})
    assert code == 2 and payload["error"] == "invalid_job"
