"""The two source databases, behind one interface."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, LiteralString

import psycopg
import pymysql

POSTGRES_JSON_TYPES = frozenset({114, 3802})  # json, jsonb
MYSQL_JSON_TYPES = frozenset({pymysql.constants.FIELD_TYPE.JSON})

PRIMARY_KEY_SQL: LiteralString = """
    SELECT k.column_name
    FROM information_schema.table_constraints c
    JOIN information_schema.key_column_usage k
      ON k.constraint_name = c.constraint_name
     AND k.table_schema = c.table_schema AND k.table_name = c.table_name
    WHERE c.constraint_type = 'PRIMARY KEY' AND c.table_schema = %s AND c.table_name = %s
    ORDER BY k.ordinal_position"""


@dataclass(frozen=True)
class SourceRows:
    """The content of a source table."""

    key: tuple[str, ...]
    columns: tuple[str, ...]
    json_columns: frozenset[str]
    rows: list[dict[str, Any]]


class SourceDatabase:
    """A database reached as its owner `oltp`. Each statement is its own transaction."""

    def __init__(self, connection: Any, json_types: frozenset[int]) -> None:
        self._connection = connection
        self._json_types = json_types

    def execute(self, statement: str) -> int:
        """Run a statement and return how many rows it changed."""
        with self._connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.rowcount

    def read(self, table: str) -> SourceRows:
        with self._connection.cursor() as cursor:
            cursor.execute(PRIMARY_KEY_SQL, tuple(table.split(".")))
            key = tuple(column for (column,) in cursor.fetchall())
            cursor.execute(f"SELECT * FROM {table}")
            columns = tuple(field[0] for field in cursor.description)
            return SourceRows(
                key=key,
                columns=columns,
                json_columns=frozenset(f[0] for f in cursor.description if f[1] in self._json_types),
                rows=[dict(zip(columns, row, strict=True)) for row in cursor.fetchall()],
            )


def connect_sources(environment: Mapping[str, str]) -> dict[str, SourceDatabase]:
    """The databases by Debezium connector type. Autocommit: every read sees the latest rows."""
    host = environment.get("SOURCE_HOST", "127.0.0.1")
    postgres = psycopg.connect(
        host=host,
        port=int(environment["COMMERCE_PORT"]),
        dbname="commerce",
        user="oltp",
        password=environment["COMMERCE_PASSWORD"],
        autocommit=True,
    )
    mysql = pymysql.connect(
        host=host,
        port=int(environment["OPERATIONS_PORT"]),
        database="operations",
        user="oltp",
        password=environment["OPERATIONS_PASSWORD"],
        autocommit=True,
    )
    return {
        "postgres": SourceDatabase(postgres, POSTGRES_JSON_TYPES),
        "mysql": SourceDatabase(mysql, MYSQL_JSON_TYPES),
    }
