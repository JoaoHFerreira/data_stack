"""The connections against the real tools, each in a container that the test starts and removes."""

from __future__ import annotations

import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator

import pytest

Start = Callable[..., str]
PREFIX = "portal-test"


def docker(*arguments: str) -> str:
    result = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"docker {arguments[0]}: {result.stderr}"
    return result.stdout.strip()


@pytest.fixture(scope="session")
def start_tool() -> Iterator[Start]:
    """start_tool(image, port, *command, env={...}, ready="/health", memory="1g") -> "127.0.0.1:<port>"."""
    started = []

    def start(
        image: str,
        port: int,
        *command: str,
        env: dict[str, str] | None = None,
        ready: str = "",
        memory: str = "1g",
    ) -> str:
        name = f"{PREFIX}-{uuid.uuid4().hex[:8]}"
        variables = [part for key, value in (env or {}).items() for part in ("--env", f"{key}={value}")]
        options = ["--detach", "--name", name, "--memory", memory, "--publish", f"127.0.0.1::{port}"]
        started.append(name)
        docker("run", *options, *variables, image, *command)
        address = docker("port", name, f"{port}/tcp").splitlines()[0]
        if ready:
            _wait(f"http://{address}{ready}", name)
        return address

    yield start
    for name in started:
        subprocess.run(["docker", "rm", "--force", "--volumes", name], capture_output=True, check=False)


def _wait(url: str, name: str, seconds: int = 180) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=3):  # noqa: S310
                return
        except (urllib.error.URLError, OSError):
            time.sleep(1)
    logs = ["docker", "logs", "--tail", "30", name]
    log = subprocess.run(logs, capture_output=True, text=True, check=False)
    pytest.fail(f"{url} did not answer in {seconds} s:\n{log.stdout}{log.stderr}")


def answered(content: dict) -> list[str]:
    """The kinds of tools that answered."""
    return [one["kind"] for one in content["connections"] if one["state"] == "connected"]


def away(content: dict) -> dict[str, str]:
    """The kinds of tools that did not, and why."""
    return {one["kind"]: one["why"] for one in content["connections"] if one["state"] == "away"}
