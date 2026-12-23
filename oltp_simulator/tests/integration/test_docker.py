"""The built image (needs Docker): it applies the schema, seeds both databases and runs a workload."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from typing import Any

import pytest

from oltp_simulator import schema
from oltp_simulator.config import Config
from tests.integration.conftest import make_config

pytestmark = [pytest.mark.integration, pytest.mark.docker]
IMAGE = os.environ.get("SIMULATOR_IMAGE", "oltp-simulator:dev")


@pytest.fixture(scope="module", autouse=True)
def image_available() -> None:
    """Skip without the image; with REQUIRE_IMAGE (``make test-image``, as in CI) fail instead."""
    if shutil.which("docker"):
        inspect = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
        if inspect.returncode == 0:
            return
    missing = pytest.fail if os.environ.get("REQUIRE_IMAGE") else pytest.skip
    missing(f"image {IMAGE} not found: run `make image` first")


@pytest.fixture
def databases() -> Iterator[Config]:
    """Names of a database pair that the image creates; dropped afterwards."""
    cfg = make_config("image")
    yield cfg
    schema.drop(cfg, database=True)


def run_image(cfg: Config, *args: str) -> dict[str, Any]:
    """``oltp-sim`` in the image, with its own config file, on the host network; returns the JSON line."""
    env = {"OLTP_PG_PASSWORD": cfg.postgres.password, "OLTP_MYSQL_PASSWORD": cfg.mysql.password}
    plain = {
        "OLTP_PG_HOST": cfg.postgres.host,
        "OLTP_PG_PORT": cfg.postgres.port,
        "OLTP_PG_USER": cfg.postgres.user,
        "OLTP_PG_DATABASE": cfg.postgres.database,
        "OLTP_MYSQL_HOST": cfg.mysql.host,
        "OLTP_MYSQL_PORT": cfg.mysql.port,
        "OLTP_MYSQL_USER": cfg.mysql.user,
        "OLTP_MYSQL_DATABASE": cfg.mysql.database,
        "OLTP_SEED_SCALE": "0.2",
    }
    options = [arg for name, value in plain.items() for arg in ("-e", f"{name}={value}")]
    options += [arg for name in env for arg in ("-e", name)]  # by name: no password on the command line
    proc = subprocess.run(
        ["docker", "run", "--rm", "--network", "host", *options, IMAGE, *args],
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, **env},
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    result: dict[str, Any] = json.loads(proc.stdout.strip().splitlines()[-1])
    return result


def test_image_seeds_and_runs_both_databases(databases: Config) -> None:
    seeded = run_image(databases, "seed", "--apply-schema", "--json")
    assert seeded["status"] == "ok" and seeded["total_rows"] > 0, seeded
    run_image(databases, "simulate", "--once", "20", "--rate", "0", "--json")
    stats = run_image(databases, "stats", "--check", "--json")
    assert {table["database"] for table in stats["tables"]} == {"postgres", "mysql"}
    assert all(table["rows"] > 0 for table in stats["tables"]), stats["tables"]
