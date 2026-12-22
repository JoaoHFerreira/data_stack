"""The engines run as their images do: a command, a job, a result line. No part of them is faked
except the connection to the source database (``duckdb_file_bronze.py``) and to Kafka
(``brokerless_applier.py``).

``DUCKDB_BRONZE_PYTHON``, ``DUCKDB_SILVER_CMD``, ``DUCKDB_GOLD_CMD`` and ``CDC_APPLIER_PYTHON``
replace the commands, to reuse environments.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pytest

from stack_lineage.sources import PipelineReader

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
PIPELINE = ROOT / "airflow/dags/domains/commerce/lake_daily.yaml"


def engine_command(variable: str, project: str, program: str) -> list[str]:
    if os.environ.get(variable):
        return shlex.split(os.environ[variable])
    return ["uv", "run", "--quiet", "--frozen", "--project", str(ROOT / project), program]


def silver_command() -> list[str]:
    return engine_command("DUCKDB_SILVER_CMD", "processors/duckdb/silver", "duckdb-silver")


def _refuse_a_real_bucket(job: dict[str, Any]) -> None:
    """The jobs of the pipeline name s3://lake. Without a local S3 they would reach AWS."""
    endpoint = os.environ.get("AWS_ENDPOINT_URL_S3", "")
    is_local = urllib.parse.urlsplit(endpoint).hostname in ("127.0.0.1", "0.0.0.0", "localhost")
    assert is_local or "s3://" not in json.dumps(job), f"this job would write to a real bucket: {job}"


def engine_environment() -> dict[str, str]:
    """Without the variables that would make uv use the environment of these tests."""
    return {k: v for k, v in os.environ.items() if k not in ("UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV")}


def run_engine(command: list[str], job: dict[str, Any]) -> dict[str, Any]:
    _refuse_a_real_bucket(job)
    environment = engine_environment()
    environment["SOURCE_DB_PASSWORD"] = "unused"  # named by the pipeline's job; a file needs none
    process = subprocess.run(
        [*command, "--job-json", json.dumps(job)],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    assert process.returncode == 0, process.stderr
    result: dict[str, Any] = json.loads(process.stdout.strip().splitlines()[-1])
    return result


@dataclass(frozen=True)
class Stack:
    """A source database and a lake on local disk, with the engines that move the data."""

    folder: Path

    @property
    def source_file(self) -> Path:
        return self.folder / "source.duckdb"

    def bronze(self, job: dict[str, Any]) -> dict[str, Any]:
        python = engine_command("DUCKDB_BRONZE_PYTHON", "processors/duckdb/bronze", "python")
        return run_engine([*python, str(HERE / "duckdb_file_bronze.py"), str(self.source_file)], job)

    def silver(self, job: dict[str, Any]) -> dict[str, Any]:
        return run_engine(silver_command(), job)

    def path(self, name: str) -> str:
        return str(self.folder / "lake" / name)

    def source_rows(self, query: str) -> list[dict[str, Any]]:
        with duckdb.connect(str(self.source_file), read_only=True) as con:
            result = con.execute(query)
            names = [column[0] for column in result.description or []]
            return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


@pytest.fixture(scope="session")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Stack:
    stack = Stack(tmp_path_factory.mktemp("stack"))
    with duckdb.connect(str(stack.source_file)) as con:
        con.execute((HERE / "source.sql").read_text())
    return stack


def bronze_job(stack: Stack, table: str, folder: str) -> dict[str, Any]:
    source = {"type": "postgres", "host": "db.test", "database": "shop", "user": "reader", "table": table}
    return {"version": 1, "source": source, "target": {"path": stack.path(folder)}}


@dataclass(frozen=True)
class Clients:
    """The untidy table: a job that uses every kind of step, run by both engines."""

    stack: Stack
    bronze_job: dict[str, Any]
    silver_job: dict[str, Any]
    bronze_result: dict[str, Any]
    silver_result: dict[str, Any]


def clients_silver_job(stack: Stack) -> dict[str, Any]:
    return {
        "version": 1,
        "source": {
            "path": stack.path("bronze/crm/clients"),
            "where": "UpdatedAt >= TIMESTAMP '2026-01-01 00:00:00'",
        },
        "transform": {
            "exclude": ["InternalNote"],
            "rename": {"ClientID": "client_id", "FullName": "name"},
            "snake_case": True,
            "trim": True,
            "empty_to_null": True,
            "lowercase": ["e_mail"],
            "cast": {"client_id": "bigint", "signup_date": "date", "credit_limit": "decimal(10,2)"},
            "defaults": {"country": "BR"},
            "filters": ["country <> 'TEST'"],
        },
        "deduplicate": {"keys": ["client_id"], "order_by": ["updated_at"]},
        "quality": {
            "on_cast_error": "quarantine",
            "rules": [
                {"type": "not_null", "columns": ["e_mail"], "action": "drop"},
                {"type": "range", "column": "credit_limit", "min": 0, "action": "quarantine"},
                {
                    "type": "expression",
                    "name": "has_name",
                    "expression": "length(name) > 0",
                    "action": "warn",
                },
                {"type": "unique", "columns": ["e_mail"], "action": "quarantine"},
            ],
            "quarantine": {"path": stack.path("quarantine/crm/clients"), "mode": "overwrite"},
        },
        "audit": {"record_hash": True, "record_hash_columns": ["client_id", "name", "e_mail"]},
        "target": {"path": stack.path("silver/crm/clients")},
    }


@pytest.fixture(scope="session")
def clients(stack: Stack) -> Clients:
    bronze = bronze_job(stack, "crm.clients", "bronze/crm/clients")
    silver = clients_silver_job(stack)
    return Clients(stack, bronze, silver, stack.bronze(bronze), stack.silver(silver))


@pytest.fixture(scope="session")
def lake_daily_orders(stack: Stack) -> tuple[Stack, list[str]]:
    """The two `orders` jobs of the real pipeline, with the lake on local disk."""
    variables = {
        "lake_bronze_uri": stack.path("bronze"),
        "lake_silver_uri": stack.path("silver"),
        "lake_quarantine_uri": stack.path("quarantine"),
    }
    runs = {run.label.split(".")[-1]: run for run in PipelineReader(variables).read(PIPELINE)}
    for task, engine in (("bronze_orders", stack.bronze), ("silver_orders", stack.silver)):
        job = runs[task].job
        assert job is not None
        engine(json.loads(json.dumps(job.raw).replace("s3://lake", stack.path(""))))
    arguments = ["--pipeline", str(PIPELINE), "--read-lake"]
    return stack, [*arguments, *(f"--var={name}={value}" for name, value in variables.items())]
