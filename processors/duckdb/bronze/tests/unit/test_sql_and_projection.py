"""Quoting and the SELECT that COPY writes."""

from __future__ import annotations

from datetime import UTC, datetime

import duckdb
import pytest

from duckdb_bronze import sql
from duckdb_bronze.errors import JobRuntimeError
from duckdb_bronze.projection import Column, build_select, column_expression, describe


def test_identifier_and_literal_quoting() -> None:
    assert sql.ident('we"ird') == '"we""ird"'
    assert sql.literal("it's") == "'it''s'"
    assert sql.mysql_ident("a`b") == "`a``b`"
    assert sql.mysql_literal("it's \\ ok") == "'it''s \\\\ ok'"


def test_quoted_literals_round_trip_through_duckdb() -> None:
    nasty = "x'); DROP TABLE t; --\\n"
    statement = f"SELECT {sql.literal(nasty)} AS {sql.ident(nasty)}"
    assert duckdb.connect().execute(statement).fetchone() == (nasty,)


@pytest.mark.parametrize(
    ("type_id", "type_name", "expected"),
    [
        ("bigint", "BIGINT", '"c"'),
        ("decimal", "DECIMAL(12,2)", '"c"'),
        ("timestamp with time zone", "TIMESTAMP WITH TIME ZONE", '"c"'),
        ("varchar", "VARCHAR", '"c"'),
        ("varchar", "JSON", 'CAST("c" AS VARCHAR) AS "c"'),
        ("timestamp_ns", "TIMESTAMP_NS", 'CAST("c" AS TIMESTAMP) AS "c"'),
        ("uuid", "UUID", 'CAST("c" AS VARCHAR) AS "c"'),
        ("list", "INTEGER[]", 'CAST("c" AS VARCHAR) AS "c"'),
        ("hugeint", "HUGEINT", 'CAST("c" AS VARCHAR) AS "c"'),
    ],
)
def test_column_expression(type_id: str, type_name: str, expected: str) -> None:
    assert column_expression(Column("c", type_id, type_name)) == expected


def test_describe_does_not_need_to_run_the_query() -> None:
    con = duckdb.connect()
    columns = describe(con, "SELECT 1::SMALLINT AS a, 'x'::JSON AS b")
    assert columns == [Column("a", "smallint", "SMALLINT"), Column("b", "varchar", "JSON")]


def test_build_select_adds_metadata_columns() -> None:
    select = build_select(
        "SELECT 1 AS a",
        [Column("a", "integer", "INTEGER")],
        ingested_at=datetime(2025, 8, 30, 22, 17, 32, 123456, tzinfo=UTC),
        source_uri="postgres://h:5432/d/t",
    )
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    row = con.execute(f"SELECT a, _ingested_at::VARCHAR, _source FROM ({select})").fetchone()
    assert row == (1, "2025-08-30 22:17:32.123456+00", "postgres://h:5432/d/t")


def test_build_select_rejects_clashes_and_unknown_partitions() -> None:
    columns = [Column("_ingested_at", "integer", "INTEGER")]
    with pytest.raises(JobRuntimeError, match="already has column"):
        build_select("SELECT 1", columns, ingested_at=datetime.now(UTC), source_uri="x")
    assert build_select("SELECT 1", columns, ingested_at=None, source_uri="x")
    with pytest.raises(JobRuntimeError, match="partition_by"):
        build_select("SELECT 1", columns, ingested_at=None, source_uri="x", partition_by=["p"])
