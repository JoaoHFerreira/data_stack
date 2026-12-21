"""``oltp-sim stats``: row counts and freshness of every table, plus fingerprints.

A *fingerprint* is a hash of a table's rows in primary-key order. The tests use it
to prove determinism (same seed -> same data); time-typed columns can be excluded
because the workload stamps rows with the database clock.
"""

from __future__ import annotations

import hashlib
from typing import Any

from oltp_simulator.config import Config
from oltp_simulator.db import connect_mysql, connect_pg
from oltp_simulator.schema.tables import MYSQL_TABLES, PG_TABLES

PG_TIME_TYPES = {"timestamp with time zone", "timestamp without time zone", "date", "time without time zone"}
MYSQL_TIME_TYPES = {"datetime", "timestamp", "date", "time"}


def row_counts(cfg: Config) -> dict[str, int]:
    out: dict[str, int] = {}
    with connect_pg(cfg.postgres) as pg:
        for t in PG_TABLES:
            row = pg.execute(f"SELECT count(*) FROM {t.name}").fetchone()  # type: ignore[arg-type]
            out[t.name] = int(row[0]) if row else 0
    my = connect_mysql(cfg.mysql)
    try:
        with my.cursor() as cur:
            for t in MYSQL_TABLES:
                cur.execute(f"SELECT count(*) FROM `{t.name}`")
                r = cur.fetchone()
                out[t.name] = int(r[0]) if r else 0
    finally:
        my.close()
    return out


def table_stats(cfg: Config) -> list[dict[str, Any]]:
    """One entry per table: database, temperature, rows, max(updated_at)."""
    out: list[dict[str, Any]] = []
    with connect_pg(cfg.postgres) as pg:
        for t in PG_TABLES:
            row = pg.execute(f"SELECT count(*), max(updated_at) FROM {t.name}").fetchone()  # type: ignore[arg-type]
            assert row is not None
            out.append(
                {
                    "database": "postgres",
                    "table": t.name,
                    "temperature": t.temperature,
                    "rows": int(row[0]),
                    "max_updated_at": row[1].isoformat() if row[1] else None,
                }
            )
    my = connect_mysql(cfg.mysql)
    try:
        with my.cursor() as cur:
            for t in MYSQL_TABLES:
                cur.execute(f"SELECT count(*), max(updated_at) FROM `{t.name}`")
                r = cur.fetchone()
                assert r is not None
                out.append(
                    {
                        "database": "mysql",
                        "table": t.name,
                        "temperature": t.temperature,
                        "rows": int(r[0]),
                        "max_updated_at": (r[1].isoformat() + "+00:00") if r[1] else None,
                    }
                )
    finally:
        my.close()
    return out


def _hash_rows(rows: Any) -> str:
    h = hashlib.sha256()
    for row in rows:
        h.update(repr(tuple(row)).encode())
        h.update(b"\n")
    return h.hexdigest()[:16]


def fingerprints(cfg: Config, exclude_time_columns: bool = False) -> dict[str, str]:
    out: dict[str, str] = {}
    with connect_pg(cfg.postgres) as pg:
        for t in PG_TABLES:
            schema, name = t.name.split(".")
            cols = pg.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                (schema, name),
            ).fetchall()
            keep = [c for c, typ in cols if not (exclude_time_columns and typ in PG_TIME_TYPES)]
            rows = pg.execute(f"SELECT {', '.join(keep)} FROM {t.name} ORDER BY {t.pk}").fetchall()  # type: ignore[arg-type]
            out[t.name] = _hash_rows(rows)
    my = connect_mysql(cfg.mysql)
    try:
        with my.cursor() as cur:
            for t in MYSQL_TABLES:
                cur.execute(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = DATABASE() AND table_name = %s ORDER BY ordinal_position",
                    (t.name,),
                )
                keep = [
                    c for c, typ in cur.fetchall() if not (exclude_time_columns and typ in MYSQL_TIME_TYPES)
                ]
                cur.execute(f"SELECT {', '.join(f'`{c}`' for c in keep)} FROM `{t.name}` ORDER BY `{t.pk}`")
                out[t.name] = _hash_rows(cur.fetchall())
    finally:
        my.close()
    return out


def format_table(stats: list[dict[str, Any]]) -> str:
    lines = [f"{'database':9s} {'table':24s} {'temp':5s} {'rows':>10s}  max(updated_at)"]
    for s in stats:
        updated = s["max_updated_at"] or "-"
        lines.append(
            f"{s['database']:9s} {s['table']:24s} {s['temperature']:5s} {s['rows']:>10,d}  {updated}"
        )
    total = sum(s["rows"] for s in stats)
    lines.append(f"{'':9s} {'TOTAL':24s} {'':5s} {total:>10,d}")
    return "\n".join(lines)
