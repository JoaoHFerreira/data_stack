"""PostgreSQL through DuckDB's ``postgres_scanner`` (binary COPY protocol, streaming)."""

from __future__ import annotations

import duckdb

from duckdb_bronze import sql
from duckdb_bronze.sources.base import ALIAS, Source


class PostgresSource(Source):
    duckdb_type = "postgres"
    extension = "postgres_scanner"

    def settings(self) -> list[str]:
        return [
            # numeric without (p,s) or with p > 38 -> exact text instead of a lossy DOUBLE
            "SET pg_numeric_as_varchar = true",
            # arrays -> PostgreSQL text form ('{1,2}'), also works for mixed dimensions
            "SET pg_array_as_varchar = true",
        ]

    def relation_sql(self, con: duckdb.DuckDBPyConnection) -> str:
        if self.config.query is not None:
            query = sql.literal(self.config.query)
            return f"SELECT * FROM postgres_query({sql.literal(ALIAS)}, {query})"
        schema, table = self.config.table_parts
        # catalog scan: parallel ctid ranges inside one exported snapshot
        return f"SELECT * FROM {ALIAS}.{sql.ident(schema or 'public')}.{sql.ident(table)}"
