"""Lakes on MinIO, with the image of the chart. One key only reads, another may also store results."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

PROJECT = Path(__file__).resolve().parents[2]
ROOT = PROJECT.parent
CHART = ROOT / "k8s/charts/minio"
ADMIN = ("minioadmin", "minioadmin-dev-only")
READER = ("lake-reader", "quality-test-only-reader")
RUNNER = ("quality-runner", "quality-test-only-runner")


def docker(*arguments: str) -> str:
    result = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"docker {arguments[0]}: {result.stdout}{result.stderr}"
    return result.stdout.strip()


def image(values: dict[str, str]) -> str:
    return f"{values['repository']}:{values['tag']}"


class Lake:
    def __init__(self, address: str, client: str = "") -> None:
        self.address, self.client = address, client

    def add(self, bucket: str) -> None:
        self.administer(f"mc mb lake/{bucket}")

    def administer(self, script: str) -> None:
        login = f"mc alias set lake http://{self.address} {ADMIN[0]} {ADMIN[1]}\n"
        options = ["--rm", "--memory", "256m", "--network", "host", "--entrypoint", "/bin/sh"]
        docker("run", *options, self.client, "-ec", login + script)

    def keys(self, user: tuple[str, str]) -> dict[str, str]:
        return {
            "AWS_ENDPOINT_URL": f"http://{self.address}",
            "AWS_ALLOW_HTTP": "true",
            "AWS_REGION": "us-east-1",
            "AWS_ACCESS_KEY_ID": user[0],
            "AWS_SECRET_ACCESS_KEY": user[1],
        }

    def write(self, *changes: dict) -> None:
        """By the code of cdc-applier, in its own environment."""
        script = Path(__file__).with_name("apply_changes.py")
        command = ["uv", "run", "--quiet", "--frozen", "--project", ROOT / "cdc/applier", "python", script]
        result = subprocess.run(
            command,
            input=json.dumps(changes),
            env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **self.keys(ADMIN)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


@pytest.fixture(scope="session")
def lake() -> Iterator[Lake]:
    images = yaml.safe_load((CHART / "values.yaml").read_text())
    name = f"quality-test-{uuid.uuid4().hex[:8]}"
    user = ["--env", f"MINIO_ROOT_USER={ADMIN[0]}", "--env", f"MINIO_ROOT_PASSWORD={ADMIN[1]}"]
    options = ["--detach", "--name", name, "--memory", "1g", "--publish", "127.0.0.1::9000"]
    try:
        docker("run", *options, *user, image(images["image"]), "server", "/data")
        address = docker("port", name, "9000/tcp").splitlines()[0]
        _wait(f"http://{address}/minio/health/ready")
        lake = Lake(address, image(images["client"]["image"]))
        lake.administer(_users())
        yield lake
    finally:
        subprocess.run(["docker", "rm", "--force", "--volumes", name], capture_output=True, check=False)


def _users() -> str:
    """The reader of the chart, and a runner with those rights of silver-runner that this needs."""
    reader = json.loads((CHART / "files/read-only-policy.json").read_text().replace("__BUCKET__", "*"))
    store = {"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::*/quality/*"]}
    runner = {**reader, "Statement": [*reader["Statement"], store]}
    script = ""
    for (name, secret), policy in ((READER, reader), (RUNNER, runner)):
        script += f"""mc admin user add lake {name} {secret}
echo '{json.dumps(policy)}' > /tmp/{name}.json
mc admin policy create lake {name} /tmp/{name}.json
mc admin policy attach lake {name} --user {name}
"""
    return script


def _wait(url: str, seconds: int = 60) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=3):
                return
        except (urllib.error.URLError, OSError):
            time.sleep(0.5)
    pytest.fail(f"{url} did not answer in {seconds} s")
