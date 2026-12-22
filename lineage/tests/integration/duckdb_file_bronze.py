"""Runs the real duckdb-bronze, reading a DuckDB file where it would read PostgreSQL.

    python duckdb_file_bronze.py SOURCE_FILE --job-json '...'

Everything after the source (types, metadata columns, Parquet files, result line) is the engine's
own code. Runs in the environment of processors/duckdb/bronze.
"""

from __future__ import annotations

import sys

from duckdb_bronze import cli, sources, sql
from duckdb_bronze.sources.postgres import PostgresSource


def main() -> int:
    source_file = sys.argv[1]

    class DuckDBFileSource(PostgresSource):
        def attach(self, con):
            con.execute(f"ATTACH {sql.literal(source_file)} AS src (READ_ONLY)")

        def relation_sql(self, con):
            if self.config.query is None:
                return super().relation_sql(con)
            con.execute("USE src")
            return f"SELECT * FROM ({self.config.query})"

    sources.SOURCES["postgres"] = DuckDBFileSource
    return cli.main(sys.argv[2:])


if __name__ == "__main__":
    raise SystemExit(main())
