"""Source databases. Add one by subclassing :class:`Source` and registering it here."""

from __future__ import annotations

from duckdb_bronze.config import DuckDBOptions, SourceConfig
from duckdb_bronze.sources.base import Source
from duckdb_bronze.sources.mysql import MySQLSource
from duckdb_bronze.sources.postgres import PostgresSource

SOURCES: dict[str, type[Source]] = {
    "postgres": PostgresSource,
    "mysql": MySQLSource,
}


def get_source(config: SourceConfig, options: DuckDBOptions, password: str | None) -> Source:
    return SOURCES[config.type](config, options, password)


__all__ = ["SOURCES", "Source", "get_source"]
