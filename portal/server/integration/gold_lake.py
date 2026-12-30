"""A small lake with every gold table, and Trino on it: for the tests of the portal and of api/.

The gold files are written by the gold processor with the SQL of the pipeline (write_gold.py has the orders),
and the tables are registered by the job of analytics/. Trino has the files, version and memory of its chart.
"""

from __future__ import annotations

import base64
import importlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from portal_server.pipelines import Job, read_jobs

REPOSITORY = Path(__file__).resolve().parents[3]
CHARTS = REPOSITORY / "k8s/charts"
GOLD = REPOSITORY / "processors/duckdb/gold"
KEYS = {"AWS_ACCESS_KEY_ID": "test-user", "AWS_SECRET_ACCESS_KEY": "test-password", "AWS_REGION": "us-east-1"}
START = (
    "rm -rf /etc/trino/* && echo $FILES | base64 -d | tar x -C /etc/trino && "
    "exec /usr/lib/trino/bin/launcher run --etc-dir /etc/trino"
)


def run(*command: str | Path, **environment: str) -> str:
    # The gold processor has an environment of its own.
    inherited = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    result = subprocess.run(
        command, env={**inherited, **environment}, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def image_of(chart: str) -> str:
    image = yaml.safe_load((CHARTS / chart / "values.yaml").read_text())["image"]
    return f"{image['repository']}:{image['tag']}"


def chart_files() -> str:
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w") as archive:
        archive.add(CHARTS / "trino/files/etc", arcname=".")
    return base64.b64encode(content.getvalue()).decode()


def address_inside(published: str) -> str:
    """How another container reaches a container whose port is published on this computer."""
    name = run("docker", "ps", "--filter", f"publish={published.split(':')[1]}", "--format", "{{.Names}}")
    networks = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
    return run("docker", "inspect", name.strip(), "--format", networks).strip()


@pytest.fixture(scope="module")
def minio(start_tool):
    keys = {
        "MINIO_ROOT_USER": KEYS["AWS_ACCESS_KEY_ID"],
        "MINIO_ROOT_PASSWORD": KEYS["AWS_SECRET_ACCESS_KEY"],
    }
    return start_tool(
        image_of("minio"), 9000, "server", "/data", env=keys, ready="/minio/health/live", memory="512m"
    )


def gold_job(job: Job, silver: Path) -> dict:
    inputs = {item.name: {"path": str(silver / item.name)} for item in job.inputs}
    target = {"path": f"s3://lake/gold/{job.target.domain}/{job.target.name}"}
    return {"version": 1, "inputs": inputs, "query": job.query, "keys": job.keys, "target": target}


@pytest.fixture(scope="module")
def gold(minio, tmp_path_factory):
    silver = tmp_path_factory.mktemp("lake") / "silver"
    jobs = [gold_job(job, silver) for job in read_jobs(REPOSITORY).found if job.target.layer == "gold"]
    script = Path(__file__).with_name("write_gold.py")
    lake = {"AWS_ENDPOINT_URL_S3": f"http://{minio}", "AWS_ALLOW_HTTP": "true", "PYTHONPATH": str(GOLD)}
    python = ["uv", "run", "--quiet", "--frozen", "--directory", GOLD, "python"]
    run(*python, script, silver, json.dumps(jobs), **KEYS, **lake)


def start_trino(start_tool, minio) -> str:
    """Trino with the files, version and memory of its chart, on the lake in this MinIO."""
    limits = yaml.safe_load((CHARTS / "trino/values.yaml").read_text())["resources"]["limits"]
    lake = {"AWS_ENDPOINT_URL_S3": f"http://{address_inside(minio)}:9000", "LAKE_BUCKET": "lake"}
    address = start_tool(
        image_of("trino"),
        8080,
        "sh",
        "-c",
        START,
        env={**KEYS, **lake, "FILES": chart_files()},
        ready="/v1/info",
        memory=limits["memory"].replace("Mi", "m"),
    )
    return f"http://{address}"


@pytest.fixture(scope="module")
def url(start_tool, minio, gold, tmp_path_factory):
    address = start_trino(start_tool, minio)
    folder = REPOSITORY / "analytics/tables"
    definitions = {
        path.relative_to(folder).with_suffix("").as_posix(): yaml.safe_load(path.read_text())
        for path in (folder / "gold").rglob("*.yaml")
    }
    file = tmp_path_factory.mktemp("definitions") / "tables.json"
    file.write_text(json.dumps(definitions))
    job = REPOSITORY / "analytics/jobs/register_tables.py"
    run(sys.executable, "-I", job, file, TRINO_URL=address, LAKE_GOLD_URI="s3://lake/gold")
    return address


def definitions(kind):
    paths = (REPOSITORY / "analytics" / kind).rglob("*.yaml")
    return {path.with_suffix("").as_posix(): yaml.safe_load(path.read_text()) for path in paths}


def published_cards():
    """The SQL of each card as the job of analytics/ sends it to Metabase."""
    sys.path.insert(0, str(REPOSITORY / "analytics/jobs"))
    try:
        with_formulas = importlib.import_module("publish_dashboards").with_formulas
    finally:
        sys.path.pop(0)
    published = with_formulas(definitions("dashboards"), definitions("metrics"))
    return {card["name"]: card["sql"] for dashboard in published.values() for card in dashboard["cards"]}
