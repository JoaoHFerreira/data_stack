"""Integration helpers and fixtures (re-exported by conftest.py).

Real PostgreSQL, MySQL and S3, and the real CLI in a subprocess.

Services come from the env vars of ``docs/component-contract.md`` (defaults = local dev):
``TEST_PG_*``, ``TEST_MYSQL_*``, ``TEST_S3_ENDPOINT`` (unset: a moto server is started on
``SPARK_BRONZE_MOTO_PORT``, default 9101) and ``AWS_*``. Every database and bucket this
suite creates starts with ``spark_bronze`` / ``spark-bronze`` and is dropped at the end.
The CLI needs the jars: ``SPARK_BRONZE_JARS`` (``make test-integration`` sets it).
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3
import psycopg
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq
import pymysql
import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PASSWORD_ENV = "SPARK_BRONZE_IT_DB_PASSWORD"
SUFFIX = uuid.uuid4().hex[:8]


def env(name: str, default: str) -> str:
    return os.environ.get(name) or default


@dataclass(frozen=True)
class Service:
    host: str
    port: int
    user: str
    password: str


PG = Service(
    env("TEST_PG_HOST", "localhost"),
    int(env("TEST_PG_PORT", "5432")),
    env("TEST_PG_USER", "test"),
    env("TEST_PG_PASSWORD", "test"),
)
MYSQL = Service(
    env("TEST_MYSQL_HOST", "127.0.0.1"),
    int(env("TEST_MYSQL_PORT", "3306")),
    env("TEST_MYSQL_USER", "test"),
    env("TEST_MYSQL_PASSWORD", "test"),
)
AWS = {
    "AWS_ACCESS_KEY_ID": env("AWS_ACCESS_KEY_ID", "test"),
    "AWS_SECRET_ACCESS_KEY": env("AWS_SECRET_ACCESS_KEY", "test"),
    "AWS_REGION": env("AWS_REGION", "us-east-1"),
}


@dataclass
class Database:
    """A database created for this test session."""

    type: str
    service: Service
    name: str

    def source(self, **fields: Any) -> dict[str, Any]:
        """A job ``source`` section pointing at this database."""
        return {
            "type": self.type,
            "host": self.service.host,
            "port": self.service.port,
            "database": self.name,
            "user": self.service.user,
            "password_env": PASSWORD_ENV,
            **fields,
        }

    def execute(self, *statements: str) -> list[tuple[Any, ...]]:
        rows: list[tuple[Any, ...]] = []
        if self.type == "postgres":
            with psycopg.connect(**_pg_kwargs(self.name), autocommit=True) as conn:
                for statement in statements:
                    cursor = conn.execute(statement)
                    rows = cursor.fetchall() if cursor.description else []
        else:
            conn = pymysql.connect(**_mysql_kwargs(self.name), autocommit=True)
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SET SESSION sql_mode = ''")  # allows the zero date fixture
                    for statement in statements:
                        cursor.execute(statement)
                        rows = list(cursor.fetchall())
            finally:
                conn.close()
        return rows


def _pg_kwargs(dbname: str) -> dict[str, Any]:
    return {"host": PG.host, "port": PG.port, "user": PG.user, "password": PG.password, "dbname": dbname}


def _mysql_kwargs(database: str | None) -> dict[str, Any]:
    kwargs = {"host": MYSQL.host, "port": MYSQL.port, "user": MYSQL.user, "password": MYSQL.password}
    return {**kwargs, "database": database} if database else kwargs


@pytest.fixture(scope="session")
def pg() -> Iterator[Database]:
    name = f"spark_bronze_it_{SUFFIX}"
    with psycopg.connect(**_pg_kwargs("postgres"), autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
        # A non-UTC default proves the processor normalises the session time zone.
        conn.execute(f"ALTER DATABASE {name} SET timezone TO 'America/Sao_Paulo'")
    database = Database("postgres", PG, name)
    try:
        yield database
    finally:
        with psycopg.connect(**_pg_kwargs("postgres"), autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture(scope="session")
def mysql() -> Iterator[Database]:
    name = f"spark_bronze_it_{SUFFIX}"
    Database("mysql", MYSQL, "").execute(f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
    database = Database("mysql", MYSQL, name)
    try:
        yield database
    finally:
        Database("mysql", MYSQL, "").execute(f"DROP DATABASE IF EXISTS {name}")


@dataclass
class S3:
    endpoint: str
    bucket: str
    client: Any

    def target(self, prefix: str, **fields: Any) -> dict[str, Any]:
        return {
            "path": f"s3://{self.bucket}/{prefix}",
            "s3": {"endpoint_url": self.endpoint, "allow_http": self.endpoint.startswith("http://")},
            **fields,
        }

    def keys(self, prefix: str) -> list[str]:
        """Object keys under ``prefix``, relative to it."""
        paginator = self.client.get_paginator("list_objects_v2")
        start = prefix.rstrip("/") + "/" if prefix else ""
        keys = []
        for page in paginator.paginate(Bucket=self.bucket, Prefix=start):
            keys += [item["Key"].removeprefix(start) for item in page.get("Contents", [])]
        return sorted(keys)

    def data_files(self, prefix: str) -> list[str]:
        """Parquet keys under ``prefix`` that a reader would see (no ``_``/``.`` files)."""
        return [key for key in self.keys(prefix) if _is_data_file(key)]

    def read_table(self, prefix: str, tmp_path: Path) -> pa.Table:
        download_id = uuid.uuid4().hex[:6]
        local = tmp_path / f"s3-{download_id}"
        for key in self.data_files(prefix):
            destination = local / key
            destination.parent.mkdir(parents=True, exist_ok=True)
            self.client.download_file(self.bucket, f"{prefix}/{key}", str(destination))
        return read_dataset(local)


def _is_data_file(key: str) -> bool:
    hidden = key.rsplit("/", 1)[-1].startswith(("_", "."))
    return key.endswith(".parquet") and not hidden


def _free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


@contextlib.contextmanager
def _moto_server() -> Iterator[str]:
    port = int(env("SPARK_BRONZE_MOTO_PORT", "9101"))
    if not _free(port):
        raise RuntimeError(f"port {port} is busy; set SPARK_BRONZE_MOTO_PORT or TEST_S3_ENDPOINT")
    process = subprocess.Popen(
        [sys.executable, "-m", "moto.server", "-H", "127.0.0.1", "-p", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while _free(port):
            if time.monotonic() > deadline or process.poll() is not None:
                raise RuntimeError("moto server did not start")
            time.sleep(0.2)
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(scope="session")
def s3() -> Iterator[S3]:
    endpoint = os.environ.get("TEST_S3_ENDPOINT")
    with contextlib.ExitStack() as stack:
        if not endpoint:
            endpoint = stack.enter_context(_moto_server())
        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=AWS["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=AWS["AWS_SECRET_ACCESS_KEY"],
            region_name=AWS["AWS_REGION"],
        )
        bucket = f"spark-bronze-it-{SUFFIX}"
        client.create_bucket(Bucket=bucket)
        try:
            yield S3(endpoint, bucket, client)
        finally:
            for key in S3(endpoint, bucket, client).keys(""):
                client.delete_object(Bucket=bucket, Key=key)
            client.delete_bucket(Bucket=bucket)


@dataclass
class CliResult:
    code: int
    payload: dict[str, Any]
    stdout: str
    stderr: str
    lines: list[str] = field(default_factory=list)


def jars_dir() -> str:
    jars = os.environ.get("SPARK_BRONZE_JARS", str(ROOT / ".jars"))
    if not list(Path(jars).glob("*.jar")):
        pytest.fail(f"no jars in {jars}: run `make jars` or set SPARK_BRONZE_JARS")
    return jars


def cli_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    environment = dict(os.environ)
    environment.update(AWS)
    environment.update(
        {
            "PYTHONPATH": str(SRC),
            "SPARK_BRONZE_JARS": jars_dir(),
            PASSWORD_ENV: PG.password,
        }
    )
    environment.update(extra or {})
    return environment


def run_cli(
    job: dict[str, Any], password: str | None = None, extra_env: dict[str, str] | None = None
) -> CliResult:
    document = {"version": 1, **job}
    # Keep the JVM small on shared machines (other suites may run at the same time).
    spark = document.setdefault("engine_options", {}).setdefault("spark", {})
    spark.setdefault("cores", 2)
    spark.setdefault("driver_memory", "768m")
    environment = cli_env(extra_env)
    if password is not None:
        environment[PASSWORD_ENV] = password
    completed = subprocess.run(
        [sys.executable, "-m", "spark_bronze", "--job-json", json.dumps(document)],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=300,
    )
    lines = completed.stdout.splitlines()
    # The contract: stdout holds the result as its last line; this processor prints only that line.
    assert len(lines) == 1, f"stdout: {completed.stdout!r}\nstderr: {completed.stderr[-3000:]}"
    return CliResult(completed.returncode, json.loads(lines[0]), completed.stdout, completed.stderr, lines)


@pytest.fixture
def cli() -> Callable[..., CliResult]:
    """``cli(job, password=None)``: run the processor; the result must be a success (exit 0)."""

    def call(job: dict[str, Any], password: str | None = None, expect: int = 0) -> CliResult:
        result = run_cli(job, password)
        assert result.code == expect, f"exit {result.code}: {result.payload}\n{result.stderr[-3000:]}"
        return result

    return call


def read_dataset(path: Path) -> pa.Table:
    """Read a bronze dataset the way downstream readers do (hive partitions, hidden files skipped)."""
    return ds.dataset(str(path), format="parquet", partitioning="hive").to_table()


def data_files(path: Path) -> list[str]:
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*.parquet"))


def all_entries(path: Path) -> list[str]:
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*"))


def schema_of(path: Path) -> pa.Schema:
    return pq.read_schema(next(path.rglob("*.parquet")))


RESULT_TYPES = {
    pa.int8(): "tinyint",
    pa.int16(): "smallint",
    pa.int32(): "int",
    pa.int64(): "bigint",
    pa.float32(): "float",
    pa.float64(): "double",
    pa.bool_(): "boolean",
    pa.string(): "string",
    pa.binary(): "binary",
    pa.date32(): "date",
    pa.timestamp("us"): "timestamp",
    pa.timestamp("us", tz="UTC"): "timestamp",
}


def written_columns(schema: pa.Schema) -> list[dict[str, str]]:
    """The ``columns`` a result line must have for a Parquet file with this schema."""

    def name(kind: pa.DataType) -> str:
        if pa.types.is_decimal(kind):
            return f"decimal({kind.precision},{kind.scale})"
        return RESULT_TYPES.get(kind, "other")

    return [{"name": field.name, "type": name(field.type)} for field in schema]


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    return tmp_path / "lake"
