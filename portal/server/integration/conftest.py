"""The connections against the real tools, each in a container that the test starts and removes."""

from __future__ import annotations

from containers import docker, start_tool  # noqa: F401 - a fixture, and what the tests take from here
from gold_lake import gold, minio, url  # noqa: F401 - fixtures


def answered(content: dict) -> list[str]:
    """The kinds of tools that answered."""
    return [one["kind"] for one in content["connections"] if one["state"] == "connected"]


def away(content: dict) -> dict[str, str]:
    """The kinds of tools that did not, and why."""
    return {one["kind"]: one["why"] for one in content["connections"] if one["state"] == "away"}
