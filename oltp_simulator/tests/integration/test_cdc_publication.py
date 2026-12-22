"""The publication and Debezium's signal and heartbeat tables (``public.debezium_*``).

The simulator does not create them: the database setup does (in Kubernetes the oltp-simulator
chart's bootstrap Job), before or after ``schema apply``. Debezium only sees their rows when
they are in the publication.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator

import pytest
from psycopg import sql

from oltp_simulator import schema
from oltp_simulator.config import Config
from oltp_simulator.db import connect_pg
from oltp_simulator.schema.postgres import CDC_TABLES
from oltp_simulator.schema.tables import PG_TABLES

pytestmark = pytest.mark.integration

BUSINESS = {t.name for t in PG_TABLES}
EVERYTHING = BUSINESS | set(CDC_TABLES)

# columns as in the bootstrap Job of k8s/charts/oltp-simulator
CDC_DDL = (
    "CREATE TABLE public.debezium_signal "
    "(id varchar(42) PRIMARY KEY, type varchar(32) NOT NULL, data varchar(2048))",
    "CREATE TABLE public.debezium_heartbeat (id int PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now())",
)


def _create_cdc_tables(cfg: Config, owner: str | None = None) -> None:
    with connect_pg(cfg.postgres, autocommit=True) as pg:
        for ddl in CDC_DDL:
            pg.execute(ddl)  # type: ignore[arg-type]
        for name in CDC_TABLES if owner else ():
            pg.execute(f"ALTER TABLE {name} OWNER TO {owner}")  # type: ignore[arg-type]


def _published(cfg: Config) -> set[str]:
    with connect_pg(cfg.postgres) as pg:
        rows = pg.execute(
            "SELECT schemaname || '.' || tablename FROM pg_publication_tables WHERE pubname = 'dbz_commerce'"
        )
        return {name for (name,) in rows}


def test_tables_created_after_apply_are_added_by_the_next_apply(
    db_factory: Callable[..., Config],
) -> None:
    cfg = db_factory(seeded=False)
    assert _published(cfg) == BUSINESS  # without the tables: as before
    _create_cdc_tables(cfg)
    assert _published(cfg) == BUSINESS  # creating them does not publish them
    schema.apply(cfg)
    assert _published(cfg) == EVERYTHING
    schema.apply(cfg)
    assert _published(cfg) == EVERYTHING


def test_tables_that_exist_before_the_publication_are_in_it(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory(seeded=False)
    schema.drop(cfg)  # drops the publication and the business schemas, not public.*
    _create_cdc_tables(cfg)
    schema.apply(cfg)
    assert _published(cfg) == EVERYTHING
    schema.apply(cfg)
    assert _published(cfg) == EVERYTHING


def test_a_signal_row_is_in_the_replication_stream(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory(seeded=False)
    _create_cdc_tables(cfg)
    schema.apply(cfg)
    slot = f"oltp_it_{os.getpid()}_slot"
    with connect_pg(cfg.postgres, autocommit=True) as pg:
        pg.execute("SELECT pg_create_logical_replication_slot(%s, 'pgoutput')", (slot,))
        try:
            pg.execute("INSERT INTO public.debezium_signal VALUES ('it-signal', 'log', NULL)")
            pg.execute("INSERT INTO public.debezium_heartbeat (id) VALUES (1)")
            messages = [
                bytes(data)
                for (data,) in pg.execute(
                    "SELECT data FROM pg_logical_slot_get_binary_changes(%s, NULL, NULL, "
                    "'proto_version', '1', 'publication_names', 'dbz_commerce')",
                    (slot,),
                )
            ]
        finally:  # a forgotten slot keeps WAL until the disk is full
            pg.execute("SELECT pg_drop_replication_slot(%s)", (slot,))
    relations = [m for m in messages if m.startswith(b"R")]
    assert any(b"public\0debezium_signal\0" in m for m in relations)
    assert any(b"public\0debezium_heartbeat\0" in m for m in relations)
    assert any(m.startswith(b"I") and b"it-signal" in m for m in messages)


@pytest.fixture
def unprivileged(db_factory: Callable[..., Config]) -> Iterator[Config]:
    """A database owned and applied by a role that is not a superuser, like ``oltp``."""
    admin = db_factory(seeded=False)
    name = f"oltp_it_{os.getpid()}_app"
    os.environ["OLTP_IT_APP_PASSWORD"] = "test"
    database = sql.Identifier(f"{admin.postgres.database}_app")
    role = sql.Identifier(name)
    cfg = admin.with_overrides(
        postgres={
            "database": f"{admin.postgres.database}_app",
            "user": name,
            "password_env": "OLTP_IT_APP_PASSWORD",
        }
    )
    with connect_pg(admin.postgres, database="postgres", autocommit=True) as pg:
        pg.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'test'").format(role))
        try:
            pg.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(database, role))
            yield cfg
        finally:
            pg.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(database))
            pg.execute(sql.SQL("DROP ROLE {}").format(role))


@pytest.mark.parametrize("owned", [True, False])
def test_apply_publishes_only_the_tables_its_role_owns(
    unprivileged: Config, owned: bool, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = unprivileged
    schema.apply(cfg, target="postgres", create_database=False)
    admin = cfg.with_overrides(
        postgres={"user": os.environ.get("TEST_PG_USER") or "test", "password_env": "OLTP_IT_PG_PASSWORD"}
    )
    _create_cdc_tables(admin, owner=cfg.postgres.user if owned else None)
    with caplog.at_level(logging.WARNING):
        schema.apply(cfg, target="postgres", create_database=False)  # must not fail either way
    assert _published(cfg) == (EVERYTHING if owned else BUSINESS)
    assert ("belongs to another role" in caplog.text) is not owned
