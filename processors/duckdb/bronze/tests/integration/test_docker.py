"""End-to-end with the image (needs Docker): PostgreSQL and MySQL in, Parquet out, on disk and on S3."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pyarrow.parquet as pq
import pymysql
import pytest

from tests.conftest import read_dataset
from tests.integration.conftest import PASSWORD_ENV, S3

pytestmark = pytest.mark.docker
IMAGE = os.environ.get("BRONZE_IMAGE", "duckdb-bronze:dev")


@pytest.fixture(scope="module", autouse=True)
def image_available() -> None:
    """Skip without the image; with REQUIRE_IMAGE (``make test-image``, as in CI) fail instead."""
    if shutil.which("docker"):
        inspect = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
        if inspect.returncode == 0:
            return
    missing = pytest.fail if os.environ.get("REQUIRE_IMAGE") else pytest.skip
    missing(f"image {IMAGE} not found: run `make image` first")


def run_image(job: dict[str, Any], *options: str) -> dict[str, Any]:
    """Run the job in the image (host network: the services are local) and return its result line."""
    env = [PASSWORD_ENV, "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION"]
    passed = [arg for name in env for arg in ("-e", name)]  # by name: no value on the command line
    command = ["docker", "run", "--rm", "--network", "host", *passed, *options, IMAGE]
    proc = subprocess.run(
        [*command, "--job-json", json.dumps(job)], capture_output=True, text=True, timeout=300, check=False
    )
    assert proc.returncode == 0, proc.stderr
    result: dict[str, Any] = json.loads(proc.stdout.strip().splitlines()[-1])
    return result


def test_image_writes_a_postgres_table_to_disk(
    pg: psycopg.Connection[Any], pg_job: Any, tmp_path: Path
) -> None:
    pg.execute(
        """
        DROP TABLE IF EXISTS public.image_orders;
        CREATE TABLE public.image_orders AS
            SELECT g AS id, (g / 100.0)::numeric(10, 2) AS amount,
                   CASE g % 2 WHEN 0 THEN 'BR' ELSE 'US' END AS country
            FROM generate_series(1, 1000) g;
        """
    )
    lake = tmp_path / "lake"
    lake.mkdir()
    lake.chmod(0o777)  # the image writes as its own user
    job = pg_job("/lake/bronze/orders", table="public.image_orders", partition_by=["country"])
    result = run_image(job, "-v", f"{lake}:/lake")
    assert result["rows"] == 1000
    written = read_dataset(lake / "bronze" / "orders")
    assert sorted(written.column("id").to_pylist()) == list(range(1, 1001))
    assert set(written.column("country").to_pylist()) == {"BR", "US"}
    assert sum(written.column("amount").to_pylist()) == Decimal("5005.00")


def test_image_writes_a_mysql_table_to_s3(
    mysql: pymysql.connections.Connection[Any], mysql_job: Any, s3: S3
) -> None:
    with mysql.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS image_customers")
        cur.execute("CREATE TABLE image_customers (id INT PRIMARY KEY, name VARCHAR(40))")
        cur.execute("INSERT INTO image_customers VALUES (1, 'Ana'), (2, 'Bruno'), (3, NULL)")
    job = mysql_job(s3.path("image/customers"), table="image_customers", s3=s3.options)
    result = run_image(job)
    assert result["rows"] == 3
    keys = s3.keys("image/customers/")
    assert [key.rsplit("/", 1)[-1] for key in keys] == [f.rsplit("/", 1)[-1] for f in result["files"]]
    body = s3.client.get_object(Bucket=s3.bucket, Key=keys[0])["Body"].read()
    rows = pq.read_table(io.BytesIO(body)).select(["id", "name"]).to_pylist()
    assert sorted(rows, key=lambda row: row["id"]) == [
        {"id": 1, "name": "Ana"},
        {"id": 2, "name": "Bruno"},
        {"id": 3, "name": None},
    ]
