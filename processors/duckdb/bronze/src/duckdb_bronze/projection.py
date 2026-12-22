"""The final SELECT: portable Parquet types plus the ``_ingested_at`` / ``_source`` columns.

Type rule (spec "Types"): integers of every width and sign, float/double, decimal, boolean,
string, binary, date, timestamp and timestamptz are written as they are. Timestamps of
other precisions become microsecond timestamps. Everything else (JSON, UUID, TIME,
INTERVAL, ENUM, BIT, lists, structs, maps, HUGEINT, ...) becomes a string.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

import duckdb

from duckdb_bronze import sql
from duckdb_bronze.config import METADATA_COLUMNS
from duckdb_bronze.errors import JobRuntimeError

KEEP: Final = frozenset(
    {
        "boolean",
        "tinyint",
        "smallint",
        "integer",
        "bigint",
        "utinyint",
        "usmallint",
        "uinteger",
        "ubigint",
        "float",
        "double",
        "decimal",
        "varchar",
        "blob",
        "date",
        "timestamp",
        "timestamp with time zone",
    }
)
TO_MICROS: Final = frozenset({"timestamp_s", "timestamp_ms", "timestamp_ns"})


# Where the name of the result line (spec "Result line") is not DuckDB's own name.
RESULT_TYPES: Final = {
    "integer": "int",
    "uinteger": "uint",
    "varchar": "string",
    "blob": "binary",
    "timestamp with time zone": "timestamp",
}


@dataclass(frozen=True)
class Column:
    name: str
    type_id: str  # DuckDBPyType.id, e.g. "decimal", "timestamp with time zone"
    type_name: str  # str(DuckDBPyType), e.g. "DECIMAL(12,2)", "JSON"

    @property
    def result_type(self) -> str:
        """The type name of the result line, for a column of the written SELECT."""
        if self.type_id == "decimal":
            return self.type_name.lower().replace(" ", "")
        if self.type_id not in KEEP:
            return "other"
        return RESULT_TYPES.get(self.type_id, self.type_id)


def describe(con: duckdb.DuckDBPyConnection, relation_sql: str) -> list[Column]:
    """Column names and DuckDB types of a SELECT (binds it, does not run it)."""
    relation = con.sql(relation_sql)
    return [Column(n, t.id, str(t)) for n, t in zip(relation.columns, relation.types, strict=True)]


def column_expression(column: Column) -> str:
    """SELECT item for one source column under the type rule."""
    name = sql.ident(column.name)
    if column.type_id in KEEP and not (column.type_id == "varchar" and column.type_name != "VARCHAR"):
        return name  # (a VARCHAR alias such as JSON falls through to the cast)
    target = "TIMESTAMP" if column.type_id in TO_MICROS else "VARCHAR"
    return f"CAST({name} AS {target}) AS {name}"


def build_select(
    relation_sql: str,
    columns: Sequence[Column],
    *,
    ingested_at: datetime | None,
    source_uri: str,
    partition_by: Sequence[str] = (),
) -> str:
    """The SELECT that COPY writes. ``ingested_at=None`` disables the metadata columns."""
    names = [c.name for c in columns]
    items = [column_expression(c) for c in columns]
    if ingested_at is not None:
        clash = [name for name in METADATA_COLUMNS if name in names]
        if clash:
            raise JobRuntimeError(
                f"the source already has column(s) {clash}; set target.add_metadata_columns: false "
                "or rename them in source.query"
            )
        stamp = ingested_at.strftime("%Y-%m-%d %H:%M:%S.%f+00")
        items.append(f"TIMESTAMPTZ {sql.literal(stamp)} AS {sql.ident(METADATA_COLUMNS[0])}")
        items.append(f"CAST({sql.literal(source_uri)} AS VARCHAR) AS {sql.ident(METADATA_COLUMNS[1])}")
        names.extend(METADATA_COLUMNS)
    missing = [p for p in partition_by if p not in names]
    if missing:
        raise JobRuntimeError(f"partition_by column(s) {missing} are not in the result columns {names}")
    return f"SELECT {', '.join(items)} FROM ({relation_sql}) AS source_rows"
