"""Integration suite: real PostgreSQL, MySQL, S3 and DuckDB extensions.

Services come from the env vars of docs/component-contract.md (defaults = local dev):
TEST_PG_HOST/PORT/USER/PASSWORD, TEST_MYSQL_HOST/PORT/USER/PASSWORD, TEST_S3_ENDPOINT
(unset: a moto server is started on 127.0.0.1:${TEST_MOTO_PORT:-9102}). Each session
creates its own databases and bucket named ``duckdb_bronze_<random>`` and drops them.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
import psycopg
import pymysql
import pytest
from botocore.config import Config as BotoConfig

from duckdb_bronze import extensions

HERE = Path(__file__).parent
PROJECT = HERE.parent.parent
SUFFIX = uuid.uuid4().hex[:8]
PASSWORD_ENV = "DUCKDB_BRONZE_TEST_PASSWORD"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.fspath)).is_relative_to(HERE):
            item.add_marker(pytest.mark.integration)


@dataclass(frozen=True)
class Service:
    host: str
    port: int
    user: str
    password: str


def _service(prefix: str, host: str, port: int) -> Service:
    return Service(
        host=os.environ.get(f"{prefix}_HOST", host),
        port=int(os.environ.get(f"{prefix}_PORT", str(port))),
        user=os.environ.get(f"{prefix}_USER", "test"),
        password=os.environ.get(f"{prefix}_PASSWORD", "test"),
    )


PG = _service("TEST_PG", "localhost", 5432)
MYSQL = _service("TEST_MYSQL", "127.0.0.1", 3306)


# ----------------------------------------------------------------------- extensions


@pytest.fixture(scope="session", autouse=True)
def installed_extensions() -> None:
    """Use $DUCKDB_BRONZE_EXTENSION_DIR (default .duckdb-extensions); install from PyPI wheels."""
    os.environ.setdefault(extensions.DIR_ENV, str(PROJECT / ".duckdb-extensions"))
    try:
        extensions.verify()
    except extensions.ExtensionError:
        extensions.install("pypi", os.environ[extensions.DIR_ENV])
        extensions.verify()


# ---------------------------------------------------------------------- postgres


@pytest.fixture(scope="session")
def pg_database() -> Iterator[str]:
    name = f"duckdb_bronze_{SUFFIX}"
    with _pg_admin() as con:
        con.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with _pg_admin() as con:
            con.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _pg_admin() -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=PG.host,
        port=PG.port,
        user=PG.user,
        password=PG.password,
        dbname="postgres",
        autocommit=True,
    )


@pytest.fixture(scope="session")
def pg(pg_database: str) -> Iterator[psycopg.Connection[Any]]:
    """Autocommit connection to the test database, for seeding."""
    con = psycopg.connect(
        host=PG.host,
        port=PG.port,
        user=PG.user,
        password=PG.password,
        dbname=pg_database,
        autocommit=True,
    )
    yield con
    con.close()


@pytest.fixture
def pg_job(pg_database: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv(PASSWORD_ENV, PG.password)

    def build(
        target: str | Path, *, table: str | None = None, query: str | None = None, **kw: Any
    ) -> Any:
        return _job("postgres", PG, pg_database, target, table, query, kw)

    return build


# ------------------------------------------------------------------------- mysql


@pytest.fixture(scope="session")
def mysql_database() -> Iterator[str]:
    name = f"duckdb_bronze_{SUFFIX}"
    with _mysql(None) as con, con.cursor() as cur:
        cur.execute(f"CREATE DATABASE `{name}`")
    try:
        yield name
    finally:
        with _mysql(None) as con, con.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{name}`")


def _mysql(database: str | None) -> pymysql.connections.Connection[Any]:
    return pymysql.connect(
        host=MYSQL.host,
        port=MYSQL.port,
        user=MYSQL.user,
        password=MYSQL.password,
        database=database,
        autocommit=True,
    )


@pytest.fixture(scope="session")
def mysql(mysql_database: str) -> Iterator[pymysql.connections.Connection[Any]]:
    con = _mysql(mysql_database)
    yield con
    con.close()


@pytest.fixture
def mysql_job(mysql_database: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv(PASSWORD_ENV, MYSQL.password)

    def build(
        target: str | Path, *, table: str | None = None, query: str | None = None, **kw: Any
    ) -> Any:
        return _job("mysql", MYSQL, mysql_database, target, table, query, kw)

    return build


def _job(
    kind: str,
    service: Service,
    database: str,
    target: str | Path,
    table: str | None,
    query: str | None,
    options: dict[str, Any],
) -> dict[str, Any]:
    source: dict[str, Any] = {
        "type": kind,
        "host": service.host,
        "port": service.port,
        "database": database,
        "user": options.pop("user", service.user),
        "password_env": PASSWORD_ENV,
    }
    if table is not None:
        source["table"] = table
    if query is not None:
        source["query"] = query
    if "fetch_size" in options:
        source["fetch_size"] = options.pop("fetch_size")
    engine = options.pop("duckdb", None)
    job: dict[str, Any] = {
        "version": 1,
        "source": source,
        "target": {"path": str(target), **options},
    }
    if engine is not None:
        job["engine_options"] = {"duckdb": engine}
    return job


# ---------------------------------------------------------------------------- s3


@dataclass(frozen=True)
class S3:
    endpoint: str
    bucket: str
    client: Any

    @property
    def options(self) -> dict[str, Any]:
        """``target.s3`` for this endpoint."""
        return {"endpoint_url": self.endpoint, "allow_http": self.endpoint.startswith("http://")}

    def path(self, prefix: str) -> str:
        return f"s3://{self.bucket}/{prefix}"

    def keys(self, prefix: str = "") -> list[str]:
        paginator = self.client.get_paginator("list_objects_v2")
        return sorted(
            obj["Key"]
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix)
            for obj in page.get("Contents", [])
        )


def _wait_for_port(host: str, port: int, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex((host, port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"nothing listens on {host}:{port}")


@pytest.fixture(scope="session")
def s3_endpoint() -> Iterator[str]:
    configured = os.environ.get("TEST_S3_ENDPOINT")
    if configured:
        yield configured.rstrip("/")
        return
    port = int(os.environ.get("TEST_MOTO_PORT", "9102"))
    server = subprocess.Popen(
        [sys.executable, "-m", "moto.server", "-H", "127.0.0.1", "-p", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_port("127.0.0.1", port)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest.fixture(scope="session")
def s3_credentials(s3_endpoint: str) -> Iterator[None]:
    """AWS_* for the test S3.

    Our own moto accepts anything; a given endpoint uses the env (or test/test).
    """
    names = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION", "AWS_SESSION_TOKEN")
    saved = {name: os.environ.get(name) for name in names}
    own_server = not os.environ.get("TEST_S3_ENDPOINT")
    for name, default in zip(names[:3], ("test", "test", "us-east-1"), strict=True):
        os.environ[name] = default if own_server else os.environ.get(name, default)
    if own_server:
        os.environ.pop("AWS_SESSION_TOKEN", None)
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(scope="session")
def s3(s3_endpoint: str, s3_credentials: None) -> Iterator[S3]:
    client = boto3.client(
        "s3",
        endpoint_url=s3_endpoint,
        region_name=os.environ["AWS_REGION"],
        config=BotoConfig(
            s3={"addressing_style": "path"}, request_checksum_calculation="when_required"
        ),
    )
    bucket = f"duckdb-bronze-{SUFFIX}"
    client.create_bucket(Bucket=bucket)
    store = S3(s3_endpoint, bucket, client)
    try:
        yield store
    finally:
        keys = store.keys()
        for start in range(0, len(keys), 1000):
            batch = [{"Key": k} for k in keys[start : start + 1000]]
            client.delete_objects(Bucket=bucket, Delete={"Objects": batch})
        client.delete_bucket(Bucket=bucket)
