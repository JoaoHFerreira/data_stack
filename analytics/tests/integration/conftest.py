"""Trino in Docker with the configuration and the memory of the chart, and an S3 bucket.

S3 is TEST_S3_ENDPOINT, else a moto server. Trino uses the host's network to reach either.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import boto3
import pytest
import yaml

from lake import CHARTS

CHART = CHARTS / "trino"
MOTO_PORT = int(os.environ.get("ANALYTICS_MOTO_PORT", "9121"))
TRINO_PORT = int(os.environ.get("ANALYTICS_TRINO_PORT", "18085"))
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


@pytest.fixture(scope="session")
def trino_url(s3_endpoint, bucket, tmp_path_factory):
    """The chart's pod: its image, files and memory. Only the port differs, 8080 is often taken."""
    folder = tmp_path_factory.mktemp("trino") / "etc"
    shutil.copytree(CHART / "files/etc", folder)
    config = folder / "config.properties"
    config.write_text(config.read_text().replace("8080", str(TRINO_PORT)))
    for path in [*folder.parents][:3] + [folder, *folder.rglob("*")]:
        path.chmod(0o755)
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    image = values["image"]
    environment = {**KEYS, "AWS_ENDPOINT_URL_S3": s3_endpoint, "LAKE_BUCKET": bucket}
    name = f"analytics-trino-{uuid.uuid4().hex[:8]}"
    command = ["docker", "run", "--detach", "--name", name, "--network", "host", "--read-only"]
    command += ["--memory", values["resources"]["limits"]["memory"].replace("Mi", "m"), "--cap-drop", "ALL"]
    command += [
        "--tmpfs",
        "/tmp:exec",
        "--tmpfs",
        "/data/trino:uid=1000",
        "--volume",
        f"{folder}:/etc/trino:ro",
    ]
    for key, value in environment.items():
        command += ["--env", f"{key}={value}"]
    subprocess.run([*command, f"{image['repository']}:{image['tag']}"], check=True, stdout=subprocess.DEVNULL)
    try:
        yield f"http://127.0.0.1:{TRINO_PORT}"
    finally:
        subprocess.run(["docker", "rm", "--force", name], check=False, stdout=subprocess.DEVNULL)
