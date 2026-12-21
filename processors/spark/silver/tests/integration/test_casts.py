"""Each cast rule of the spec evaluated in isolation as Spark SQL (shared local session)."""

import datetime as dt
from decimal import Decimal

import pytest

from silver_spark import sqlgen as q
from silver_spark.plan import (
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
from silver_spark.spec import _parse_cast

UTC = dt.UTC


pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def con(spark):
    return spark


def _py(value):
    if isinstance(value, dt.datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)  # the session and the test process are UTC
    return value


STRING_INPUT = InputColumn("x", STRING)
INTEGER_INPUT = InputColumn("x", INTEGER)
FLOAT_INPUT = InputColumn("x", FLOAT)
DECIMAL_10_2_INPUT = InputColumn("x", DECIMAL, 10, 2)
BOOLEAN_INPUT = InputColumn("x", BOOLEAN)
TIMESTAMP_INPUT = InputColumn("x", TIMESTAMP)


def scalar(spark, sql):
    return _py(spark.sql(sql).collect()[0][0])


def cast_values(con, spec, values, column=STRING_INPUT, sql_type="STRING"):
    cast = _parse_cast("x", spec)
    kind, silver_type = output_kind(column, cast)
    col = Column("x", "x", column, cast, kind, silver_type)
    expr = q.cast(col, "x")
    rows = ", ".join(
        f"({i}, CAST({'NULL' if v is None else q.lit(str(v))} AS {sql_type}))" for i, v in enumerate(values)
    )
    return [_py(r[0]) for r in con.sql(f"SELECT {expr} FROM VALUES {rows} AS t(i, x) ORDER BY i").collect()]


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
    assert cast_values(con, "int", [42.0, 42.5, 3e10], FLOAT_INPUT, "DOUBLE") == [42, None, None]
    assert cast_values(con, "int", ["42.00", "42.50"], DECIMAL_10_2_INPUT, "DECIMAL(10,2)") == [
        42,
        None,
    ]
    assert cast_values(con, "boolean", [1, 0, 2], INTEGER_INPUT, "BIGINT") == [True, False, None]
    assert cast_values(con, "decimal(4,1)", [123, 12345], INTEGER_INPUT, "BIGINT") == [
        Decimal("123.0"),
        None,
    ]
    assert cast_values(con, "string", ["-0.50"], DECIMAL_10_2_INPUT, "DECIMAL(10,2)") == ["-0.50"]
    assert cast_values(con, "int", [True, False], BOOLEAN_INPUT, "BOOLEAN") == [1, 0]
    assert cast_values(con, "string", ["2026-01-02 03:04:05.5Z"], TIMESTAMP_INPUT, "TIMESTAMP") == [
        "2026-01-02T03:04:05.500000Z"
    ]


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
        # subnormals: first of 15/16/17 correctly rounded digits that round-trips (not Java's 4.9e-324)
        (5e-324, "4.94065645841247e-324"),
        (1e-310, "9.99999999999997e-311"),
        (-2.5e-320, "-2.49997216795671e-320"),
        (2.2250738585072014e-308, "2.2250738585072014e-308"),
    ],
)
def test_canonical_double(con, value, expected):
    text = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity"}.get(repr(value), repr(value))
    assert (
        scalar(con, f"SELECT {q.canonical_double('x')} FROM (SELECT CAST('{text}' AS DOUBLE) AS x) t")
        == expected
    )


@pytest.mark.parametrize(
    "value, sql_type, scale, expected",
    [
        ("0.0000001", "DECIMAL(10,7)", 7, "0.0000001"),
        ("-0.50", "DECIMAL(10,2)", 2, "-0.50"),
        ("1234567.5", "DECIMAL(12,1)", 1, "1234567.5"),
        (
            "12345678901234567890123456789012345.678",
            "DECIMAL(38,3)",
            3,
            "12345678901234567890123456789012345.678",
        ),
        ("42", "DECIMAL(5,0)", 0, "42"),
    ],
)
def test_canonical_decimal_is_plain(con, value, sql_type, scale, expected):
    sql = f"SELECT {q.canonical(DECIMAL, 'x', scale)} FROM (SELECT CAST('{value}' AS {sql_type}) AS x) t"
    assert scalar(con, sql) == expected


def test_portable_sql_backslash_and_varchar(con):
    assert scalar(con, q.portable_sql(r"SELECT 'a\b' = 'a' || chr(92) || 'b'")) is True
    assert scalar(con, q.portable_sql("SELECT CAST(42 AS VARCHAR) = '42'")) is True


def test_trim_whitespace_set(con):
    value = q.lit("\t\u00a0 a b \n\r\x0b\x0c")
    assert scalar(con, f"SELECT {q.trim_ws('x')} FROM (SELECT {value} AS x) t") == "a b"
