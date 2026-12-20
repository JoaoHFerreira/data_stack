"""Connections to the two source databases.

* PostgreSQL via psycopg 3 (``COPY`` for bulk loads), session time zone UTC.
* MySQL via PyMySQL, session ``time_zone='+00:00'``: every ``DATETIME(6)`` column
  in ``operations`` holds UTC wall-clock time without zone information.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, TypeVar

import psycopg
import pymysql
import pymysql.cursors

from oltp_simulator.config import DbConfig

T = TypeVar("T")

#: Strict mode so a bad value fails instead of being silently truncated.
MYSQL_SQL_MODE = (
    "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,STRICT_ALL_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,"
    "ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION"
)

PgConnection = psycopg.Connection[Any]
MySqlConnection = pymysql.connections.Connection  # type: ignore[type-arg]


def connect_pg(cfg: DbConfig, database: str | None = None, autocommit: bool = False) -> PgConnection:
    conn = psycopg.connect(
        host=cfg.host,
        port=cfg.port,
        dbname=database or cfg.database,
        user=cfg.user,
        password=cfg.password,
        connect_timeout=cfg.connect_timeout,
        application_name="oltp-simulator",
        autocommit=autocommit,
        options="-c TimeZone=UTC",
    )
    return conn


def connect_mysql(
    cfg: DbConfig,
    database: str | None = "",
    autocommit: bool = False,
    local_infile: bool = False,
) -> MySqlConnection:
    """``database=None`` connects without selecting a database (for CREATE DATABASE)."""
    return pymysql.connect(
        host=cfg.host,
        port=cfg.port,
        user=cfg.user,
        password=cfg.password or "",
        database=(cfg.database if database == "" else database),
        connect_timeout=cfg.connect_timeout,
        charset="utf8mb4",
        autocommit=autocommit,
        local_infile=local_infile,
        init_command=f"SET time_zone = '+00:00', sql_mode = '{MYSQL_SQL_MODE}'",
        program_name="oltp-simulator",
    )


def wait_for[T](fn: Callable[[], T], timeout: float, what: str) -> T:
    """Retry ``fn`` until it succeeds or ``timeout`` seconds pass (container start-up)."""
    deadline = time.monotonic() + timeout
    delay = 0.5
    while True:
        try:
            return fn()
        except (psycopg.OperationalError, pymysql.err.OperationalError) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{what} not reachable after {timeout:.0f}s: {exc}") from exc
            time.sleep(delay)
            delay = min(delay * 1.5, 5)


def pg_database_exists(cfg: DbConfig) -> bool:
    with connect_pg(cfg, database=cfg.admin_database, autocommit=True) as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (cfg.database,)).fetchone()
        return row is not None


def mysql_database_exists(cfg: DbConfig) -> bool:
    conn = connect_mysql(cfg, database=None, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (cfg.database,))
            return cur.fetchone() is not None
    finally:
        conn.close()
