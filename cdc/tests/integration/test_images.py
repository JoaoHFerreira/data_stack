"""The three built images (``make test-image``; needs Docker, a Kafka from the compose file and the test S3).

cdc-applier applies recorded Debezium messages, cdc-connect starts a worker that offers both connectors, and
cdc-connect-strimzi, which the Strimzi operator starts in a cluster, has plugins that its Kafka can load.
The whole chain from a database is test_e2e.py.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import suppress

import pytest
from confluent_kafka import Consumer, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic

import cdcctl
from conftest import CDC, COMPOSE, KAFKA, _port_open, read_delta, wait_until

pytestmark = pytest.mark.docker  # registered in conftest.py
APPLIER = os.environ.get("CDC_APPLIER_IMAGE", "cdc-applier:dev")
CONNECT = os.environ.get("CDC_CONNECT_IMAGE", "cdc-connect:dev")
STRIMZI = os.environ.get("CDC_STRIMZI_IMAGE", "cdc-connect-strimzi:dev")
CONNECTORS = {
    "io.debezium.connector.postgresql.PostgresConnector",
    "io.debezium.connector.mysql.MySqlConnector",
}
MESSAGES = CDC / "applier/tests/unit/fixtures/postgres_messages.json"


def require(image: str) -> None:
    """Skip without the image; with REQUIRE_IMAGE (``make test-image``, as in CI) fail instead."""
    if shutil.which("docker"):
        inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, check=False)
        if inspect.returncode == 0:
            return
    missing = pytest.fail if os.environ.get("REQUIRE_IMAGE") else pytest.skip
    missing(f"image {image} not found: run `make image` first")


def docker(*args: str, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)


@pytest.fixture(scope="module")
def kafka() -> Iterator[AdminClient]:
    """The Kafka of the compose file, or the one already listening; not Connect, which is under test."""
    started = not _port_open(KAFKA)
    if started:
        subprocess.run([*COMPOSE, "up", "-d", "--wait", "kafka"], check=True, timeout=600)
    yield AdminClient({"bootstrap.servers": KAFKA})
    if started:
        subprocess.run([*COMPOSE, "rm", "--stop", "--force", "--volumes", "kafka"], check=False, timeout=300)


@pytest.fixture
def topic(kafka: AdminClient) -> Iterator[str]:
    name = f"cdc.image.{uuid.uuid4().hex[:8]}.customers"
    kafka.create_topics([NewTopic(name, num_partitions=1, replication_factor=1)])[name].result(timeout=30)
    yield name
    kafka.delete_topics([name])[name].result(timeout=30)


def wait_for_coordinator(group: str, topic: str) -> None:
    """A broker that just started cannot say yet what a group committed (NOT_COORDINATOR): the applier asks
    once, and a real run would be started again."""
    consumer = Consumer({"bootstrap.servers": KAFKA, "group.id": group})

    def answers() -> bool:
        with suppress(KafkaException):
            consumer.committed([TopicPartition(topic, 0)], timeout=10)
            return True
        return False

    try:
        wait_until(answers, what=f"the group coordinator of {group}")
    finally:
        consumer.close()


def produce_recorded_changes(topic: str) -> None:
    """Snapshot, updates, an insert and a delete of two customers, as Debezium wrote them."""
    producer = Producer({"bootstrap.servers": KAFKA})
    recorded = json.loads(MESSAGES.read_text())
    for message in recorded:
        if message["topic"].endswith(".customers"):
            producer.produce(topic, key=message["key"], value=message["value"])
    assert producer.flush(30) == 0


def storage_options(endpoint: str) -> dict[str, str]:
    """For delta-rs, to read what the image wrote; the credentials are those ``s3_endpoint`` set."""
    keys = {name: os.environ[name] for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")}
    return keys | {"AWS_REGION": "us-east-1", "AWS_ENDPOINT_URL": endpoint, "AWS_ALLOW_HTTP": "true"}


def test_applier_image_applies_changes_to_s3(topic: str, s3_endpoint: tuple[str, str]) -> None:
    require(APPLIER)
    endpoint, bucket = s3_endpoint
    target = f"s3://{bucket}/{topic}/silver"
    s3 = {"endpoint_url": endpoint, "region": "us-east-1", "allow_http": True}
    job = {
        "version": 1,
        "source": {"connector": "postgres"},
        "kafka": {"bootstrap_servers": KAFKA, "group_id": topic},
        "tables": [{"name": "customers", "topic": topic, "target": {"path": target}}],
        "apply": {"delete_mode": "hard", "max_batch_seconds": 1},
        "s3": s3,
    }
    produce_recorded_changes(topic)
    wait_for_coordinator(topic, topic)  # the job's group id is the topic name
    env = ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION"]
    passed = [arg for name in env for arg in ("-e", name)]  # by name: no value on the command line
    proc = docker(
        "run", "--rm", "--network", "host", *passed, APPLIER, "--job-json", json.dumps(job), "--once"
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    result = proc.stdout.strip().splitlines()[-1]
    assert '"status":"ok"' in result, result
    rows = read_delta(target, storage_options(endpoint))
    assert [(row["id"], row["name"]) for row in rows] == [(2, "Bob")]  # customer 1 was deleted


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def offered_plugins(worker: str, url: str) -> set[str]:
    """Wait for the worker's REST API; a worker that stopped fails at once, with its log."""
    found: set[str] = set()

    def ready() -> bool:
        running = docker("inspect", "--format", "{{.State.Running}}", worker).stdout.strip()
        assert running == "true", docker("logs", "--tail", "40", worker).stdout
        with suppress(cdcctl.ConnectError):
            plugins = cdcctl.Connect(url).request("GET", "/connector-plugins")
            found.update(plugin["class"] for plugin in plugins)
        return bool(found)

    wait_until(ready, timeout=180, interval=2, what=f"Kafka Connect of {worker}")
    return found


def worker_env(name: str, port: int) -> list[str]:
    """``docker run`` options of a worker of its own: its port, group and internal topics."""
    settings = {
        "BOOTSTRAP_SERVERS": KAFKA,
        "LISTENERS": f"http://127.0.0.1:{port}",
        "REST_ADVERTISED_HOST_NAME": "127.0.0.1",
        "REST_ADVERTISED_PORT": str(port),
        "GROUP_ID": name,
        "CONFIG_STORAGE_TOPIC": f"_{name}-configs",
        "OFFSET_STORAGE_TOPIC": f"_{name}-offsets",
        "STATUS_STORAGE_TOPIC": f"_{name}-status",
        "OFFSET_STORAGE_PARTITIONS": "1",
    }
    return [arg for key, value in settings.items() for arg in ("-e", f"CONNECT_{key}={value}")]


def delete_topics(kafka: AdminClient, prefix: str) -> None:
    topics = [topic for topic in kafka.list_topics(timeout=10).topics if topic.startswith(prefix)]
    if topics:
        for deleted in kafka.delete_topics(topics).values():
            deleted.result(timeout=30)


def test_connect_image_starts_with_both_connectors(kafka: AdminClient) -> None:
    require(CONNECT)
    name = f"cdc-image-{uuid.uuid4().hex[:8]}"
    port = free_port()
    env = worker_env(name, port)
    proc = docker("run", "--detach", "--name", name, "--network", "host", *env, CONNECT)
    assert proc.returncode == 0, proc.stderr
    try:
        assert offered_plugins(name, f"http://127.0.0.1:{port}") >= CONNECTORS
    finally:
        docker("rm", "--force", name)
        delete_topics(kafka, f"_{name}-")


def loadable_plugins(listing: str) -> set[str]:
    """The classes that ``connect-plugin-path.sh list`` says it can load."""
    table = [line.split("\t") for line in listing.splitlines() if "\t" in line]  # header, then plugins
    name, loadable = table[0].index("pluginName"), table[0].index("isLoadable")
    whole = [row for row in table[1:] if len(row) == len(table[0])]  # the last line counts the plugins
    return {row[name] for row in whole if row[loadable] == "true"}


def test_strimzi_image_loads_both_connectors() -> None:
    require(STRIMZI)
    proc = docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "/opt/kafka/bin/connect-plugin-path.sh",
        STRIMZI,
        "list",
        "--plugin-path",
        "/opt/kafka/plugins",
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert loadable_plugins(proc.stdout) >= CONNECTORS, proc.stdout[-3000:]
