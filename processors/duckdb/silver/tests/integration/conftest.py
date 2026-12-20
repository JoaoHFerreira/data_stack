"""Integration services: S3 from TEST_S3_ENDPOINT, else a moto server started on port 9104."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

MOTO_PORT = int(os.environ.get("SILVER_MOTO_PORT", "9104"))


def _wait(port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"moto did not start on port {port}")


@pytest.fixture(scope="session")
def s3_endpoint():
    endpoint = os.environ.get("TEST_S3_ENDPOINT")
    if endpoint:
        yield endpoint
        return
    moto = shutil.which("moto_server") or str(Path(sys.executable).with_name("moto_server"))
    proc = subprocess.Popen(
        [moto, "-H", "127.0.0.1", "-p", str(MOTO_PORT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        _wait(MOTO_PORT)
        yield f"http://127.0.0.1:{MOTO_PORT}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def aws_env():
    env = {
        "AWS_ACCESS_KEY_ID": os.environ.get("TEST_AWS_ACCESS_KEY_ID", "test"),
        "AWS_SECRET_ACCESS_KEY": os.environ.get("TEST_AWS_SECRET_ACCESS_KEY", "test"),
        "AWS_REGION": os.environ.get("AWS_REGION", "us-east-1"),
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    if os.environ.get("TEST_S3_ENDPOINT"):  # CI passes the real test credentials as AWS_*
        env["AWS_ACCESS_KEY_ID"] = os.environ.get("AWS_ACCESS_KEY_ID", "test")
        env["AWS_SECRET_ACCESS_KEY"] = os.environ.get("AWS_SECRET_ACCESS_KEY", "test")
    return env


@pytest.fixture
def bucket(s3_endpoint, aws_env, monkeypatch):
    import boto3

    for key, value in aws_env.items():
        monkeypatch.setenv(key, value)
    client = boto3.client(
        "s3",
        endpoint_url=s3_endpoint,
        region_name=aws_env["AWS_REGION"],
        aws_access_key_id=aws_env["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=aws_env["AWS_SECRET_ACCESS_KEY"],
    )
    name = f"silver-test-{uuid.uuid4().hex[:8]}"
    client.create_bucket(Bucket=name)
    yield name, client
    objects = client.list_objects_v2(Bucket=name).get("Contents", [])
    for obj in objects:
        client.delete_object(Bucket=name, Key=obj["Key"])
    client.delete_bucket(Bucket=name)
