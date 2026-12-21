"""Bulk loaders: ``COPY ... FROM STDIN`` for PostgreSQL, batched multi-row
``INSERT`` (default) or ``LOAD DATA LOCAL INFILE`` for MySQL.

Rows arrive as dicts; each table's column order comes from the database itself
(``information_schema``), so the generators and the DDL cannot silently drift:
a missing or unknown key fails the load with a clear error.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pymysql
from psycopg.types.json import Jsonb

from oltp_simulator.db import MySqlConnection, PgConnection

log = logging.getLogger(__name__)

Row = dict[str, Any]


def _check_keys(table: str, columns: Sequence[str], row: Row) -> None:
    missing = set(columns) - set(row)
    extra = set(row) - set(columns)
    if missing or extra:
        raise ValueError(
            f"{table}: generator/DDL mismatch: missing={sorted(missing)} unknown={sorted(extra)}"
        )


class PgLoader:
    def __init__(self, conn: PgConnection) -> None:
        self.conn = conn
        self._columns: dict[str, list[str]] = {}
        self._json: dict[str, set[str]] = {}

    def columns(self, table: str) -> list[str]:
        if table not in self._columns:
            schema, name = table.split(".")
            rows = self.conn.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                (schema, name),
            ).fetchall()
            if not rows:
                raise ValueError(f"table {table} does not exist; run `oltp-sim schema apply` first")
            self._columns[table] = [r[0] for r in rows]
            self._json[table] = {r[0] for r in rows if r[1] in ("json", "jsonb")}
        return self._columns[table]

    def load(self, table: str, rows: list[Row]) -> int:
        if not rows:
            return 0
        cols = self.columns(table)
        _check_keys(table, cols, rows[0])
        json_cols = self._json[table]
        idx_json = [i for i, c in enumerate(cols) if c in json_cols]
        col_list = ", ".join(cols)
        with self.conn.cursor() as cur, cur.copy(f"COPY {table} ({col_list}) FROM STDIN") as copy:  # type: ignore[arg-type]
            for row in rows:
                values = [row[c] for c in cols]
                for i in idx_json:
                    if values[i] is not None:
                        values[i] = Jsonb(values[i])
                copy.write_row(values)
        return len(rows)

    def reset_sequences(self, tables: Sequence[tuple[str, str]]) -> None:
        """After loading explicit ids, move identity sequences past ``max(pk)``."""
        for table, pk in tables:
            self.conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', '{pk}'), "  # type: ignore[arg-type]
                f"COALESCE((SELECT max({pk}) FROM {table}), 1), "
                f"(SELECT max({pk}) IS NOT NULL FROM {table}))"
            )


def mysql_value(value: Any) -> Any:
    """Python -> PyMySQL parameter: UTC naive datetimes, JSON as text, UUID as text."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if isinstance(value, UUID):
        return str(value)
    return value


def _tsv_field(value: Any) -> str:
    """LOAD DATA default format: tab separated, ``\\N`` for NULL, backslash escapes."""
    value = mysql_value(value)
    if value is None:
        return "\\N"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, Decimal, int, float)):
        return str(value)
    text = str(value)
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


class MySqlLoader:
    def __init__(self, conn: MySqlConnection, method: str = "insert", batch_rows: int = 2000) -> None:
        self.conn = conn
        self.method = method
        self.batch_rows = batch_rows
        self._columns: dict[str, list[str]] = {}
        if method == "load_data" and not self._local_infile_enabled():
            log.warning("server has local_infile=OFF; falling back to batched INSERT for MySQL")
            self.method = "insert"

    def _local_infile_enabled(self) -> bool:
        with self.conn.cursor() as cur:
            cur.execute("SELECT @@GLOBAL.local_infile")
            row = cur.fetchone()
        return bool(row and int(row[0]))

    def columns(self, table: str) -> list[str]:
        if table not in self._columns:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = DATABASE() AND table_name = %s ORDER BY ordinal_position",
                    (table,),
                )
                cols = [r[0] for r in cur.fetchall()]
            if not cols:
                raise ValueError(f"table {table} does not exist; run `oltp-sim schema apply` first")
            self._columns[table] = cols
        return self._columns[table]

    def load(self, table: str, rows: list[Row]) -> int:
        if not rows:
            return 0
        cols = self.columns(table)
        _check_keys(table, cols, rows[0])
        if self.method == "load_data":
            return self._load_data(table, cols, rows)
        column_list = ", ".join(f"`{c}`" for c in cols)
        placeholders = ", ".join(["%s"] * len(cols))
        sql = f"INSERT INTO `{table}` ({column_list}) VALUES ({placeholders})"
        with self.conn.cursor() as cur:
            for start in range(0, len(rows), self.batch_rows):
                chunk = rows[start : start + self.batch_rows]
                # PyMySQL rewrites INSERT ... VALUES executemany into multi-row INSERTs
                cur.executemany(sql, [tuple(mysql_value(r[c]) for c in cols) for r in chunk])
        return len(rows)

    def _load_data(self, table: str, cols: list[str], rows: list[Row]) -> int:
        fd, path = tempfile.mkstemp(prefix=f"oltp-{table}-", suffix=".tsv")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                for r in rows:
                    fh.write("\t".join(_tsv_field(r[c]) for c in cols))
                    fh.write("\n")
            with self.conn.cursor() as cur:
                cur.execute(
                    f"LOAD DATA LOCAL INFILE %s INTO TABLE `{table}` CHARACTER SET utf8mb4 "
                    f"({', '.join(f'`{c}`' for c in cols)})",
                    (path,),
                )
        finally:
            os.unlink(path)
        return len(rows)


MYSQL_DUPLICATE_ENTRY = 1062


def is_mysql_duplicate(exc: BaseException) -> bool:
    return isinstance(exc, pymysql.err.IntegrityError) and exc.args and exc.args[0] == MYSQL_DUPLICATE_ENTRY  # type: ignore[return-value]
