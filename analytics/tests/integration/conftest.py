"""Trino and Metabase in Docker, with the images and the memory of their charts, and an S3 bucket.

S3 is TEST_S3_ENDPOINT, else a moto server. The containers use the host's network to reach each other.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml

from lake import CHARTS

MOTO_PORT = int(os.environ.get("ANALYTICS_MOTO_PORT", "9121"))
TRINO_PORT = int(os.environ.get("ANALYTICS_TRINO_PORT", "18085"))
METABASE_PORT = int(os.environ.get("ANALYTICS_METABASE_PORT", "18086"))
KEYS = {
    "AWS_ACCESS_KEY_ID": os.environ.get("AWS_ACCESS_KEY_ID", "test"),
    "AWS_SECRET_ACCESS_KEY": os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
    "AWS_REGION": os.environ.get("AWS_REGION", "us-east-1"),
}


def _wait_for_port(port: int, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        with socket.socket() as connection:
            if connection.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"nothing answers on port {port}")


@pytest.fixture(scope="session")
def s3_endpoint():
    if endpoint := os.environ.get("TEST_S3_ENDPOINT"):
        yield endpoint
        return
    moto = Path(sys.executable).with_name("moto_server")
    server = subprocess.Popen(
        [moto, "-H", "127.0.0.1", "-p", str(MOTO_PORT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        _wait_for_port(MOTO_PORT, 20)
        yield f"http://127.0.0.1:{MOTO_PORT}"
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest.fixture(scope="session")
def s3(s3_endpoint):
    return boto3.client(
        "s3",
        endpoint_url=s3_endpoint,
        region_name=KEYS["AWS_REGION"],
        aws_access_key_id=KEYS["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=KEYS["AWS_SECRET_ACCESS_KEY"],
    )


@pytest.fixture(scope="session")
def bucket(s3):
    name = f"analytics-test-{uuid.uuid4().hex[:8]}"
    s3.create_bucket(Bucket=name)
    yield name
    for item in s3.list_objects_v2(Bucket=name).get("Contents", []):
        s3.delete_object(Bucket=name, Key=item["Key"])
    s3.delete_bucket(Bucket=name)


@contextmanager
def _container(name: str, image: Mapping[str, str], memory: str, options: list[str], env: Mapping[str, str]):
    name = f"analytics-{name}-{uuid.uuid4().hex[:8]}"
    size = memory.replace("Mi", "m").replace("Gi", "g")
    command = ["docker", "run", "--detach", "--name", name, "--network", "host", "--memory", size]
    command += ["--cap-drop", "ALL", *options]
    for key, value in env.items():
        command += ["--env", f"{key}={value}"]
    command.append(f"{image['repository']}:{image['tag']}")
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    try:
        yield
    finally:
        subprocess.run(["docker", "rm", "--force", "--volumes", name], check=False, stdout=subprocess.DEVNULL)


def _values(chart: str, file: str = "values.yaml") -> dict[str, Any]:
    return yaml.safe_load((CHARTS / chart / file).read_text())


@pytest.fixture(scope="session")
def trino_url(s3_endpoint, bucket, tmp_path_factory):
    """The chart's pod: its image, files and memory. Only its port and its own address differ."""
    folder = tmp_path_factory.mktemp("trino") / "etc"
    shutil.copytree(CHARTS / "trino/files/etc", folder)
    config = folder / "config.properties"
    config.write_text(config.read_text().replace("8080", str(TRINO_PORT)))
    # Else Trino picks an address by itself, maybe that of a Docker network which is about to go.
    node = folder / "node.properties"
    node.write_text(f"{node.read_text()}node.internal-address=127.0.0.1\n")
    for path in [*folder.parents][:3] + [folder, *folder.rglob("*")]:
        path.chmod(0o755)
    values = _values("trino")
    options = ["--read-only", "--tmpfs", "/tmp:exec", "--tmpfs", "/data/trino:uid=1000"]
    options += ["--volume", f"{folder}:/etc/trino:ro"]
    environment = {**KEYS, "AWS_ENDPOINT_URL_S3": s3_endpoint, "LAKE_BUCKET": bucket}
    with _container("trino", values["image"], values["resources"]["limits"]["memory"], options, environment):
        yield f"http://127.0.0.1:{TRINO_PORT}"


@pytest.fixture(scope="session")
def metabase_url():
    """The chart's image and local memory. Its application database is a file in the container."""
    local = _values("metabase", "values-local.yaml")
    environment = {"MB_JETTY_PORT": str(METABASE_PORT), "MB_ANON_TRACKING_ENABLED": "false"}
    environment |= {"JAVA_OPTS": local["javaOpts"], "MB_DB_FILE": "/tmp/metabase.db"}
    memory = local["resources"]["limits"]["memory"]
    options = ["--user", "2000:2000", "--tmpfs", "/plugins:mode=1777"]
    with _container("metabase", _values("metabase")["image"], memory, options, environment):
        yield f"http://127.0.0.1:{METABASE_PORT}"
