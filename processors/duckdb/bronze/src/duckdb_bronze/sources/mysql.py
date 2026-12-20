"""MySQL through DuckDB's ``mysql_scanner`` (streamed result sets)."""

from __future__ import annotations

import duckdb

from duckdb_bronze import sql
from duckdb_bronze.errors import JobRuntimeError
from duckdb_bronze.sources.base import ALIAS, Source

#: DECIMAL wider than this cannot be a DuckDB/Parquet decimal128: read it as exact text.
MAX_DECIMAL_PRECISION = 38


class MySQLSource(Source):
    duckdb_type = "mysql"
    extension = "mysql_scanner"

    def settings(self) -> list[str]:
        tinyint1 = "true" if self.options.mysql_tinyint1_as_boolean else "false"
        return [
            # default false: TINYINT(1) can hold -128..127, a boolean would lose values
            f"SET mysql_tinyint1_as_boolean = {tinyint1}",
            # TIMESTAMP values are returned in the session zone: make it UTC
            "SET mysql_session_time_zone = '+00:00'",
        ]

    def relation_sql(self, con: duckdb.DuckDBPyConnection) -> str:
        if self.config.query is not None:
            return self._query(self.config.query)
        schema, table = self.config.table_parts
        schema = schema or self.config.database
        columns = self._columns(con, schema, table)
        if not columns:
            raise JobRuntimeError(
                f"MySQL table {schema}.{table} not found "
                f"(or user {self.config.user!r} cannot see it)"
            )
        select = ", ".join(_select_item(name, kind, precision) for name, kind, precision in columns)
        relation = self._query(
            f"SELECT {select} FROM {sql.mysql_ident(schema)}.{sql.mysql_ident(table)}"
        )
        instants = [name for name, kind, _ in columns if kind == "timestamp"]
        if not instants:
            return relation
        # MySQL TIMESTAMP is an instant (read in UTC above): mark it as timestamptz
        replace = ", ".join(
            f"CAST({sql.ident(c)} AS TIMESTAMPTZ) AS {sql.ident(c)}" for c in instants
        )
        return f"SELECT * REPLACE ({replace}) FROM ({relation})"

    def _query(self, mysql_sql: str) -> str:
        return f"SELECT * FROM mysql_query({sql.literal(ALIAS)}, {sql.literal(mysql_sql)})"

    def _columns(
        self, con: duckdb.DuckDBPyConnection, schema: str, table: str
    ) -> list[tuple[str, str, int | None]]:
        lookup = (
            "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION FROM information_schema.COLUMNS "
            f"WHERE TABLE_SCHEMA = {sql.mysql_literal(schema)} "
            f"AND TABLE_NAME = {sql.mysql_literal(table)} "
            "ORDER BY ORDINAL_POSITION"
        )
        rows = con.execute(self._query(lookup)).fetchall()
        return [(str(name), str(kind).lower(), precision) for name, kind, precision in rows]


def _select_item(name: str, kind: str, precision: int | None) -> str:
    column = sql.mysql_ident(name)
    if kind == "decimal" and precision is not None and precision > MAX_DECIMAL_PRECISION:
        return f"CAST({column} AS CHAR) AS {column}"
    return column
