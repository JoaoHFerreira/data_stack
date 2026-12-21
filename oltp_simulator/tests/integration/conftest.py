"""Integration tests: need live PostgreSQL 16 and MySQL 8.0.

Servers come from TEST_PG_* / TEST_MYSQL_* (docs/component-contract.md); defaults are
the local development values. Each test database is created here with the prefix
``oltp_it_<pid>_`` and dropped at the end, even when tests fail.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from oltp_simulator import schema
from oltp_simulator.config import Config, build_config
from oltp_simulator.seed.runner import seed

pytestmark = pytest.mark.integration

_counter = itertools.count(1)


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def make_config(suffix: str, **workload: Any) -> Config:
    os.environ["OLTP_IT_PG_PASSWORD"] = _env("TEST_PG_PASSWORD", "test")
    os.environ["OLTP_IT_MYSQL_PASSWORD"] = _env("TEST_MYSQL_PASSWORD", "test")
    raw = {
        "postgres": {
            "host": _env("TEST_PG_HOST", "localhost"),
            "port": _env("TEST_PG_PORT", "5432"),
            "user": _env("TEST_PG_USER", "test"),
            "password_env": "OLTP_IT_PG_PASSWORD",
            "database": f"oltp_it_{os.getpid()}_{suffix}_commerce",
        },
        "mysql": {
            "host": _env("TEST_MYSQL_HOST", "127.0.0.1"),
            "port": _env("TEST_MYSQL_PORT", "3306"),
            "user": _env("TEST_MYSQL_USER", "test"),
            "password_env": "OLTP_IT_MYSQL_PASSWORD",
            "database": f"oltp_it_{os.getpid()}_{suffix}_operations",
        },
        "seed": {"scale": 0.2, "seed": 42, "batch_size": 200},
        "workload": {"rate": 0, "stats_interval": 0, "pool_refresh_every": 200, **workload},
    }
    return build_config(raw, env={})


@pytest.fixture
def db_factory() -> Iterator[Callable[..., Config]]:
    """Creates empty (schema applied) database pairs; drops them all afterwards."""
    created: list[Config] = []

    def make(seeded: bool = True, **workload: Any) -> Config:
        cfg = make_config(str(next(_counter)), **workload)
        created.append(cfg)
        schema.apply(cfg)
        if seeded:
            seed(cfg)
        return cfg

    yield make
    for cfg in created:
        schema.drop(cfg, database=True)


@pytest.fixture(scope="module")
def seeded_db() -> Iterator[Config]:
    """A seeded pair shared by read-only tests of a module."""
    cfg = make_config(f"m{next(_counter)}")
    schema.apply(cfg)
    seed(cfg)
    yield cfg
    schema.drop(cfg, database=True)
