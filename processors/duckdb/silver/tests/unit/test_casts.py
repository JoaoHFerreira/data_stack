"""Each cast rule of the spec evaluated in isolation on an in-memory DuckDB."""

import datetime as dt
from decimal import Decimal

import duckdb
import pytest

from silver_duckdb import sqlgen as q
from silver_duckdb.plan import (
    BOOLEAN,
    DECIMAL,
    FLOAT,
    INTEGER,
    STRING,
    TIMESTAMP,
    Column,
    InputColumn,
    output_kind,
)
from silver_duckdb.spec import _parse_cast

UTC = dt.UTC


STRING_INPUT = InputColumn("x", STRING)


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("SET TimeZone = 'UTC'")
    yield c
    c.close()


def cast_values(con, spec, values, column=STRING_INPUT, sql_type="VARCHAR"):
    cast = _parse_cast("x", spec)
    kind, silver_type = output_kind(column, cast)
    col = Column("x", "x", column, cast, kind, silver_type)
    expr = q.cast(col, "x")
    rows = ", ".join(
        f"({i}, CAST({'NULL' if v is None else q.lit(str(v))} AS {sql_type}))" for i, v in enumerate(values)
    )
    return [r[0] for r in con.execute(f"SELECT {expr} FROM (VALUES {rows}) t(i, x) ORDER BY i").fetchall()]


def test_int(con):
    assert cast_values(con, "int", [" 42 ", "+7", "-0", "42.0", "1e3", "4 2", "2147483648", None, "007"]) == [
        42,
        7,
        0,
        None,
        None,
        None,
        None,
        None,
        7,
    ]


def test_bigint_with_thousands(con):
    spec = {"type": "bigint", "thousands_separator": "."}
    assert cast_values(con, spec, ["1.234.567", "12,5"]) == [1234567, None]


def test_double(con):
    assert cast_values(con, "double", ["1.5", ".5", "1.", "1e3", "NaN", "inf", "1e400", "1,5"]) == [
        1.5,
        0.5,
        1.0,
        1000.0,
        None,
        None,
        None,
        None,
    ]
    assert cast_values(con, {"type": "double", "decimal_separator": ","}, ["1,5"]) == [1.5]


def test_decimal_rounding(con):
    spec = "decimal(5,2)"
    assert cast_values(con, spec, ["1.235", "-1.235", "1.225", "1e2", "1234.5", "999.994", "999.995"]) == [
        Decimal("1.24"),
        Decimal("-1.24"),
        Decimal("1.23"),
        None,
        None,
        Decimal("999.99"),
        None,
    ]
    spec = {"type": "decimal(12,2)", "decimal_separator": ",", "thousands_separator": "."}
    assert cast_values(con, spec, ["1.234,56"]) == [Decimal("1234.56")]


def test_boolean(con):
    assert cast_values(con, "boolean", ["TRUE", " y ", "0", "No", "maybe", None]) == [
        True,
        True,
        False,
        False,
        None,
        None,
    ]
    spec = {"type": "boolean", "true_values": ["S", "Sim"], "false_values": ["N", "Não"]}
    assert cast_values(con, spec, ["s", "SIM", "não", "y"]) == [True, True, False, None]


def test_date(con):
    assert cast_values(
        con, "date", ["2026-12-19", "2026-02-30", "0000-01-01", "2026-1-1", " 2026-01-01 "]
    ) == [
        dt.date(2026, 12, 19),
        None,
        None,
        None,
        dt.date(2026, 1, 1),
    ]
    assert cast_values(con, {"type": "date", "format": "%d/%m/%Y"}, ["1/2/2026", "31/02/2026"]) == [
        dt.date(2026, 2, 1),
        None,
    ]


def test_timestamp_default(con):
    out = cast_values(
        con,
        "timestamp",
        [
            "2026-12-19",
            "2026-12-19 08:30",
            "2026-12-19T08:30:15.5Z",
            "2026-12-19T08:30:15-03:00",
            "2026-12-19 8:30",
            "2026-12-19 24:00",
            "2026-12-19T00:00:00+19:00",
            "2026-12-19T08:30:15.1234567",
        ],
    )
    assert out == [
        dt.datetime(2026, 12, 19, tzinfo=UTC),
        dt.datetime(2026, 12, 19, 8, 30, tzinfo=UTC),
        dt.datetime(2026, 12, 19, 8, 30, 15, 500000, tzinfo=UTC),
        dt.datetime(2026, 12, 19, 11, 30, 15, tzinfo=UTC),
        None,
        None,
        None,
        dt.datetime(2026, 12, 19, 8, 30, 15, 123456, tzinfo=UTC),
    ]


def test_timestamp_format(con):
    spec = {"type": "timestamp", "format": "%d/%m/%Y %H:%M:%S.%f %z"}
    assert cast_values(con, spec, ["19/12/2026 08:30:00.25 +01:00"]) == [
        dt.datetime(2026, 12, 19, 7, 30, 0, 250000, tzinfo=UTC)
    ]


def test_numeric_sources(con):
    assert cast_values(con, "int", [42.0, 42.5, 3e10], InputColumn("x", FLOAT), "DOUBLE") == [42, None, None]
    assert cast_values(con, "int", ["42.00", "42.50"], InputColumn("x", DECIMAL, 10, 2), "DECIMAL(10,2)") == [
        42,
        None,
    ]
    assert cast_values(con, "boolean", [1, 0, 2], InputColumn("x", INTEGER), "BIGINT") == [True, False, None]
    assert cast_values(con, "decimal(4,1)", [123, 12345], InputColumn("x", INTEGER), "BIGINT") == [
        Decimal("123.0"),
        None,
    ]
    assert cast_values(con, "string", ["-0.50"], InputColumn("x", DECIMAL, 10, 2), "DECIMAL(10,2)") == [
        "-0.50"
    ]
    assert cast_values(con, "int", [True, False], InputColumn("x", BOOLEAN), "BOOLEAN") == [1, 0]
    assert cast_values(
        con, "string", ["2026-01-02 03:04:05.5+00"], InputColumn("x", TIMESTAMP), "TIMESTAMPTZ"
    ) == ["2026-01-02T03:04:05.500000Z"]


@pytest.mark.parametrize(
    "value, expected",
    [
        (0.1, "1e-1"),
        (150.0, "1.5e2"),
        (-0.0, "0e0"),
        (0.1 + 0.2, "3.0000000000000004e-1"),
        (1e20, "1e20"),
        (-2.5e-7, "-2.5e-7"),
        (float("nan"), "NaN"),
        (float("inf"), "Infinity"),
        (float("-inf"), "-Infinity"),
        (123456789.125, "1.23456789125e8"),
    ],
)
def test_canonical_double(con, value, expected):
    query = f"SELECT {q.canonical_double('x')} FROM (SELECT CAST(? AS DOUBLE) AS x)"
    assert con.execute(query, [value]).fetchone()[0] == expected


def test_trim_whitespace_set(con):
    query = f"SELECT {q.trim_ws('x')} FROM (SELECT ? AS x)"
    assert con.execute(query, ["\t\u00a0 a b \n\r"]).fetchone()[0] == "a b"
