"""Source database dialects, by ``source.type``."""

from __future__ import annotations

from spark_bronze.dialects.base import ColumnInfo, Dialect
from spark_bronze.dialects.mysql import MySQLDialect
from spark_bronze.dialects.postgres import PostgresDialect

DIALECTS: dict[str, Dialect] = {dialect.name: dialect for dialect in (PostgresDialect(), MySQLDialect())}


def get_dialect(source_type: str) -> Dialect:
    return DIALECTS[source_type]


__all__ = ["DIALECTS", "ColumnInfo", "Dialect", "get_dialect"]
