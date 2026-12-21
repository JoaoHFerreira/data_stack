"""Unit suite: no database, no S3, no Docker, no network.

The ``fake_source`` fixture replaces the PostgreSQL/MySQL scanners with a source whose
"query" is plain DuckDB SQL, so the whole runner (projection, COPY, staging, naming,
modes) runs for real against a temporary local directory.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest

from duckdb_bronze import sources
from duckdb_bronze.sources.base import Source

DEFAULT_SQL = (
    "SELECT range::BIGINT AS id, 'name-' || range AS name, range % 3 AS bucket FROM range(10)"
)


class DuckDBOnlySource(Source):
    """``source.query`` is DuckDB SQL; ``source.table`` means :data:`DEFAULT_SQL`."""

    duckdb_type = "postgres"
    extension = "-"

    def attach(self, con: duckdb.DuckDBPyConnection) -> None:
        return None

    def settings(self) -> list[str]:
        return []

    def relation_sql(self, con: duckdb.DuckDBPyConnection) -> str:
        return self.config.query or DEFAULT_SQL


@pytest.fixture
def fake_source(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setitem(sources.SOURCES, "postgres", DuckDBOnlySource)
    yield


def make_job(target: Path | str, query: str | None = None, **target_options: Any) -> dict[str, Any]:
    """A job for the fake source writing to ``target``."""
    source: dict[str, Any] = {"type": "postgres", "host": "fake", "database": "db", "user": "u"}
    if query is None:
        source["table"] = "public.numbers"
    else:
        source["query"] = query
    engine = target_options.pop("duckdb", None)
    job: dict[str, Any] = {
        "version": 1,
        "source": source,
        "target": {"path": str(target), **target_options},
    }
    if engine is not None:
        job["engine_options"] = {"duckdb": engine}
    return job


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
