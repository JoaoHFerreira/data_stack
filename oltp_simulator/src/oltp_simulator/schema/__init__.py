"""``oltp-sim schema apply|drop``: create or remove both databases' objects."""

from __future__ import annotations

import logging

import psycopg
from psycopg import sql

from oltp_simulator.config import Config
from oltp_simulator.db import PgConnection, connect_mysql, connect_pg
from oltp_simulator.schema import mysql as my_ddl
from oltp_simulator.schema import postgres as pg_ddl
from oltp_simulator.schema.tables import ALL_TABLES, MYSQL_TABLES, PG_TABLES, TableInfo

__all__ = ["ALL_TABLES", "MYSQL_TABLES", "PG_TABLES", "TableInfo", "apply", "drop"]

log = logging.getLogger(__name__)

TARGETS = ("all", "postgres", "mysql")


def _pg_ensure_database(cfg: Config) -> None:
    pg = cfg.postgres
    with connect_pg(pg, database=pg.admin_database, autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (pg.database,)).fetchone():
            return
        log.info("creating PostgreSQL database %s", pg.database)
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(
                sql.Identifier(pg.database)
            )
        )


def _publishable_cdc_tables(conn: PgConnection, publication: str) -> list[str]:
    """The Debezium tables that exist and that this role may put in a publication (owner)."""
    owned = dict(
        conn.execute(
            "SELECT t.name, pg_has_role(c.relowner, 'USAGE') FROM unnest(%s::text[]) AS t(name) "
            "JOIN pg_class c ON c.oid = to_regclass(t.name) WHERE c.relkind IN ('r', 'p')",
            (list(pg_ddl.CDC_TABLES),),
        ).fetchall()
    )
    for name in pg_ddl.CDC_TABLES:
        if name not in owned:
            log.info("%s does not exist; not in publication %s (apply again once created)", name, publication)
        elif not owned[name]:
            log.warning(
                "%s belongs to another role; not in publication %s, so Debezium will not see it. "
                "Make this role its owner and apply again",
                name,
                publication,
            )
    return [name for name in pg_ddl.CDC_TABLES if owned.get(name)]


def apply_postgres(cfg: Config, create_database: bool = True) -> None:
    if create_database:
        _pg_ensure_database(cfg)
    cdc = cfg.postgres.cdc
    with connect_pg(cfg.postgres) as conn:
        conn.execute(pg_ddl.apply_script())  # type: ignore[arg-type]  # static DDL, no params
        if cdc is not None:
            has_pub = bool(
                cdc.publication
                and conn.execute(
                    "SELECT 1 FROM pg_publication WHERE pubname = %s", (cdc.publication,)
                ).fetchone()
            )
            roles = {r for (r,) in conn.execute("SELECT rolname FROM pg_roles").fetchall()}
            missing = [r for r in cdc.grant_select_to if r not in roles]
            if missing:
                log.info("roles %s do not exist here; skipping their SELECT grants", missing)
            extra = _publishable_cdc_tables(conn, cdc.publication) if cdc.publication else []
            for stmt in pg_ddl.cdc_statements(cdc, has_pub, roles, extra):
                conn.execute(stmt)  # type: ignore[arg-type]
        conn.commit()
    log.info("PostgreSQL schema applied on %s", cfg.postgres.display())


def apply_mysql(cfg: Config, create_database: bool = True) -> None:
    if create_database:
        conn = connect_mysql(cfg.mysql, database=None, autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute(my_ddl.create_database_sql(cfg.mysql.database))
        finally:
            conn.close()
    conn = connect_mysql(cfg.mysql, autocommit=True)
    try:
        with conn.cursor() as cur:
            for stmt in my_ddl.apply_statements():
                cur.execute(stmt)
    finally:
        conn.close()
    log.info("MySQL schema applied on %s", cfg.mysql.display())


def apply(cfg: Config, target: str = "all", create_database: bool = True) -> None:
    if target in ("all", "postgres"):
        apply_postgres(cfg, create_database)
    if target in ("all", "mysql"):
        apply_mysql(cfg, create_database)


def drop_postgres(cfg: Config, database: bool = False) -> None:
    pg = cfg.postgres
    if database:
        with connect_pg(pg, database=pg.admin_database, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(pg.database))
            )
        log.info("PostgreSQL database %s dropped", pg.database)
        return
    try:
        with connect_pg(pg) as conn:
            conn.execute(pg_ddl.drop_script(pg.cdc.publication if pg.cdc else None))  # type: ignore[arg-type]
            conn.commit()
    except psycopg.OperationalError as exc:
        if "does not exist" in str(exc):
            log.info("PostgreSQL database %s does not exist; nothing to drop", pg.database)
            return
        raise
    log.info("PostgreSQL schema dropped on %s", pg.display())


def drop_mysql(cfg: Config, database: bool = False) -> None:
    my = cfg.mysql
    conn = connect_mysql(my, database=None, autocommit=True)
    try:
        with conn.cursor() as cur:
            if database:
                cur.execute(f"DROP DATABASE IF EXISTS `{my.database}`")
                log.info("MySQL database %s dropped", my.database)
                return
            cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (my.database,))
            if cur.fetchone() is None:
                log.info("MySQL database %s does not exist; nothing to drop", my.database)
                return
            cur.execute(f"USE `{my.database}`")
            for stmt in my_ddl.drop_statements():
                cur.execute(stmt)
    finally:
        conn.close()
    log.info("MySQL schema dropped on %s", my.display())


def drop(cfg: Config, target: str = "all", database: bool = False) -> None:
    if target in ("all", "postgres"):
        drop_postgres(cfg, database)
    if target in ("all", "mysql"):
        drop_mysql(cfg, database)
