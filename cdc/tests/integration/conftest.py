"""End-to-end fixtures: Kafka + Connect (started with the compose file when not running),
Postgres/MySQL from TEST_PG_* / TEST_MYSQL_*, S3 from TEST_S3_ENDPOINT or a local moto.

Each source gets its own database (cdc_it_pg / cdc_it_my), connector, slot and
publication; everything is dropped at the end, also when a test fails.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import AdminClient
from deltalake import DeltaTable

CDC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CDC / "connectors"))
import cdcctl  # noqa: E402

KAFKA = os.environ.get("CDC_KAFKA_BOOTSTRAP", "localhost:19092")
CONNECT_URL = os.environ.get("CDC_CONNECT_URL", "http://localhost:18083")
COMPOSE = ["docker", "compose", "-f", str(CDC / "infra" / "docker-compose.yml")]
PG = {
    k: os.environ.get(f"TEST_PG_{k.upper()}", d)
    for k, d in (("host", "localhost"), ("port", "5432"), ("user", "test"), ("password", "test"))
}
MY = {
    k: os.environ.get(f"TEST_MYSQL_{k.upper()}", d)
    for k, d in (("host", "127.0.0.1"), ("port", "3306"), ("user", "test"), ("password", "test"))
}
UTC = dt.UTC
RESULTS = Path(os.environ.get("CDC_IT_RESULTS", "/tmp/cdc-it-results.json"))


def _port_open(hostport: str) -> bool:
    host, port = hostport.rsplit(":", 1)
    try:
        with socket.create_connection((host, int(port)), timeout=2):
            return True
    except OSError:
        return False


def pytest_configure(config):
    config.addinivalue_line("markers", "docker: runs a built image (test_images.py)")


@pytest.fixture(scope="session")
def stack():
    started = False
    if not (_port_open(KAFKA) and _port_open(CONNECT_URL.split("//")[1])):
        env = dict(os.environ, CDC_PG_PASSWORD=PG["password"], CDC_MYSQL_PASSWORD=MY["password"])
        subprocess.run(COMPOSE + ["up", "-d", "--wait", "kafka", "connect"], check=True, env=env, timeout=600)
        started = True
    connect = cdcctl.Connect(CONNECT_URL)
    deadline = time.monotonic() + 180
    while True:
        try:
            plugins = {p["class"] for p in connect.request("GET", "/connector-plugins")}
            if "io.debezium.connector.postgresql.PostgresConnector" in plugins:
                break
        except cdcctl.ConnectError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("Kafka Connect did not come up")
        time.sleep(2)
    yield connect
    if started and not os.environ.get("CDC_KEEP_INFRA"):
        subprocess.run(COMPOSE + ["down", "-v"], check=False, timeout=300)


@pytest.fixture(scope="session")
def s3_endpoint(tmp_path_factory):
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_REGION", "us-east-1")
    endpoint = os.environ.get("TEST_S3_ENDPOINT")
    proc = None
    if not endpoint:
        port = int(os.environ.get("CDC_IT_MOTO_PORT", "9105"))
        moto = shutil.which("moto_server") or str(Path(sys.executable).parent / "moto_server")
        proc = subprocess.Popen(
            [moto, "-H", "127.0.0.1", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        endpoint = f"http://127.0.0.1:{port}"
        for _ in range(50):
            if _port_open(f"127.0.0.1:{port}"):
                break
            time.sleep(0.2)
    bucket = f"cdc-it-{uuid.uuid4().hex[:8]}"
    boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1").create_bucket(Bucket=bucket)
    yield endpoint, bucket
    if proc:
        proc.terminate()
        proc.wait(timeout=10)


# ------------------------------------------------------------------------ the applier


def run_applier(job: dict[str, Any], *args: str, env: dict[str, str] | None = None, timeout: int = 180):
    proc = subprocess.run(
        [sys.executable, "-m", "cdc_applier", "--job-json", json.dumps(job), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=dict(os.environ, **(env or {})),
        check=False,
    )
    lines = proc.stdout.strip().splitlines()
    result = json.loads(lines[-1]) if lines else {}
    return proc.returncode, result, proc.stderr


def read_delta(path: str, storage_options: dict[str, str] | None = None) -> list[dict[str, Any]]:
    return DeltaTable(path, storage_options=storage_options).to_pyarrow_dataset().to_table().to_pylist()


# ------------------------------------------------------------------------- comparison


def norm(value: Any, json_column: bool = False) -> Any:
    if json_column and value is not None:
        return json.loads(value) if isinstance(value, str) else value
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (bytes, memoryview)):
        return bytes(value)
    return value


def comparable(rows: list[dict[str, Any]], columns: list[str], json_columns=()) -> dict[Any, dict[str, Any]]:
    key = columns[0]
    return {
        r[key] if len(columns) else None: {c: norm(r.get(c), c in json_columns) for c in columns}
        for r in rows
    }


class Source:
    """A test database with a Debezium connector (one per engine)."""

    kind = ""
    json_columns: tuple = ()

    def __init__(self, connect: cdcctl.Connect):
        self.connect = connect
        self.name = f"cdc-it-{self.kind}"
        self.connector = self.name

    # implemented per engine
    def execute(self, *statements: str) -> None: ...
    def query(self, sql: str) -> list[dict[str, Any]]: ...

    def topic(self, table: str) -> str: ...

    def register(self, overrides: dict[str, str]) -> None:
        template = cdcctl.TEMPLATES_DIR / f"{'postgres' if self.kind == 'pg' else 'mysql'}.defaults.env"
        assert template.exists()
        path = Path(f"/tmp/{self.name}-{uuid.uuid4().hex}.env")
        path.write_text("".join(f"{k}={v}\n" for k, v in overrides.items()))
        try:
            doc = cdcctl.render(path)
        finally:
            path.unlink()
        self.connector = doc["name"]
        self.unregister()  # leftovers of an interrupted run: connector + its stored offsets
        reset_kafka(f"cdc.it.{self.kind}.", f"cdc-it-{self.kind}-")
        # create STOPPED, clear offsets a previous connector of the same name left behind
        # in Connect's offsets topic, then start: a guaranteed fresh initial snapshot
        self.connect.request(
            "POST",
            "/connectors",
            {"name": self.connector, "config": doc["config"], "initial_state": "STOPPED"},
        )
        self.connect.request("DELETE", f"/connectors/{self.connector}/offsets")
        self.connect.request("PUT", f"/connectors/{self.connector}/resume")
        deadline = time.monotonic() + 120
        while cdcctl.unhealthy(self.connect.status(self.connector)):
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"{self.connector}: {cdcctl.unhealthy(self.connect.status(self.connector))}"
                )
            time.sleep(1)

    def _connector_state(self, name: str) -> str | None:
        status = self.connect.status(name) or {}
        return status.get("connector", {}).get("state")

    def unregister(self) -> None:
        """Delete the connector AND its source offsets (else a new connector with the same
        name resumes from an LSN/binlog position whose slot/binlog may be gone)."""
        name = getattr(self, "connector", None) or self.name
        if self.connect.status(name) is None:
            return
        self.connect.request("PUT", f"/connectors/{name}/stop")
        wait_until(
            lambda: self._connector_state(name) == "STOPPED",
            timeout=60,
            interval=0.5,
            what=f"{name} stopped",
        )
        self.connect.request("DELETE", f"/connectors/{name}/offsets")
        self.connect.request("DELETE", f"/connectors/{name}")
        reset_kafka(f"cdc.it.{self.kind}.", f"cdc-it-{self.kind}-")


def reset_kafka(topic_prefix: str, group_prefix: str) -> None:
    """Delete the test's topics (data, heartbeat, schema history) and consumer groups."""
    admin = AdminClient({"bootstrap.servers": KAFKA})
    names = [
        t
        for t in admin.list_topics(timeout=10).topics
        if t.startswith(topic_prefix) or topic_prefix.rstrip(".") in t
    ]
    if names:
        _wait_ignoring_errors(admin.delete_topics(names, operation_timeout=30).values())
    groups = [
        g.group_id
        for g in admin.list_consumer_groups().result(timeout=10).valid
        if g.group_id.startswith(group_prefix)
    ]
    if groups:
        _wait_ignoring_errors(admin.delete_consumer_groups(groups).values())
    deadline = time.monotonic() + 30
    while names and time.monotonic() < deadline and set(names) & set(admin.list_topics(timeout=10).topics):
        time.sleep(0.5)


def _wait_ignoring_errors(futures: Iterable[Any]) -> None:
    for future in futures:
        with suppress(Exception):  # already gone
            future.result()


def wait_until(
    check: Callable[[], bool], timeout: float = 90, interval: float = 1.0, what: str = "condition"
):
    deadline = time.monotonic() + timeout
    while True:
        if check():
            return
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(interval)


def topic_ends(topics: list[str]) -> dict[str, int]:
    consumer = Consumer({"bootstrap.servers": KAFKA, "group.id": "cdc-it-probe"})
    try:
        metadata = consumer.list_topics(timeout=10)
        ends = {}
        for topic in topics:
            if topic not in metadata.topics:
                ends[topic] = -1
                continue
            ends[topic] = sum(
                consumer.get_watermark_offsets(TopicPartition(topic, p), timeout=10)[1]
                for p in metadata.topics[topic].partitions
            )
        return ends
    finally:
        consumer.close()


def wait_settled(topics: list[str], quiet: float = 3.0, timeout: float = 90) -> None:
    """Wait until Debezium has published everything: topic ends unchanged for `quiet` s."""
    deadline = time.monotonic() + timeout
    last, since = None, time.monotonic()
    while time.monotonic() < deadline:
        ends = topic_ends(topics)
        if ends != last:
            last, since = ends, time.monotonic()
        elif time.monotonic() - since >= quiet and all(v >= 0 for v in ends.values()):
            return
        time.sleep(0.5)
    raise AssertionError(f"topics did not settle: {last}")


def record_result(name: str, value: Any) -> None:
    data = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    data[name] = value
    RESULTS.write_text(json.dumps(data, indent=2, default=str))
