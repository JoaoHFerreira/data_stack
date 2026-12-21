"""Unit-test fixtures. Unit tests need no database, no S3, no Docker and no JVM."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

BASE_JOB: dict[str, Any] = {
    "version": 1,
    "source": {
        "type": "postgres",
        "host": "db.internal",
        "database": "app",
        "user": "reader",
        "password_env": "SOURCE_DB_PASSWORD",
        "table": "public.orders",
    },
    "target": {"path": "s3://lake/bronze/sales/orders"},
}

JobFactory = Callable[..., dict[str, Any]]


def merge(base: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge ``changes`` into a copy of ``base``; a value of ``...`` deletes the key."""
    result = copy.deepcopy(base)
    for key, value in changes.items():
        if value is ...:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = value
    return result


@pytest.fixture
def job_doc() -> JobFactory:
    """``job_doc(source={...}, target={...})``: the base job with changes merged in."""

    def factory(**changes: Any) -> dict[str, Any]:
        return merge(BASE_JOB, changes)

    return factory


S3_ENV_VARS = (
    "AWS_ENDPOINT_URL_S3",
    "AWS_ENDPOINT_URL",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_ALLOW_HTTP",
)


@pytest.fixture(autouse=True)
def _clean_s3_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The S3 settings fall back to AWS_* variables; keep the developer's shell out of it."""
    for name in S3_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
