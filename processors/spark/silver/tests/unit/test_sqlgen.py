"""Generated Spark SQL text (no JVM): quoting, the portable-SQL bridge, type names."""

import datetime as dt
from decimal import Decimal

import pytest

from silver_spark import sqlgen as q
from silver_spark.plan import DECIMAL, FLOAT, INTEGER, STRING, TIMESTAMP
from silver_spark.silver_types import SilverType

UTC = dt.timezone.utc


def test_ident_and_lit():
    assert q.ident("a`b") == "`a``b`"
    assert q.lit("it's") == "'it''s'"
    # Spark string literals treat backslash as an escape: it is doubled.
    assert q.lit(r"a\.b") == r"'a\\.b'"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("status <> 'test'", "status <> 'test'"),
        (r"code LIKE 'a\b%'", r"code LIKE 'a\\b%'"),
        ("name = 'it''s'", "name = 'it''s'"),
        ("CAST(a AS VARCHAR) = 'VARCHAR'", "CAST(a AS STRING) = 'VARCHAR'"),
        ("CAST(a AS varchar(10)) = 'x'", "CAST(a AS varchar(10)) = 'x'"),
        ("a = 'x' OR CAST(b AS VARCHAR) = 'y'", "a = 'x' OR CAST(b AS STRING) = 'y'"),
        ("a = 'unterminated", "a = 'unterminated"),
    ],
)
def test_portable_sql(text, expected):
    assert q.portable_sql(text) == expected


def test_sql_types():
    assert q.sql_type(SilverType("timestamp")) == "TIMESTAMP"
    assert q.sql_type(SilverType("string")) == "STRING"
    assert q.sql_type(SilverType("int")) == "INT"
    assert q.sql_type(SilverType("decimal", 12, 2)) == "DECIMAL(12,2)"


def test_literals():
    assert q.literal(None, SilverType("int")) == "CAST(NULL AS INT)"
    assert q.literal(Decimal("1.50"), SilverType("decimal", 5, 2)) == "CAST('1.50' AS DECIMAL(5,2))"
    stamp = dt.datetime(2026, 12, 19, 8, 30, tzinfo=dt.timezone(dt.timedelta(hours=-3)))
    assert q.literal(stamp, SilverType("timestamp")) == "TIMESTAMP '2026-12-19 11:30:00'"
    assert q.literal(dt.date(2026, 1, 2), SilverType("date")) == "DATE '2026-01-02'"


def test_canonical_text_expressions():
    assert q.canonical(STRING, "x") == "x"
    assert q.canonical(INTEGER, "x") == "CAST(x AS STRING)"
    # never scientific notation for small decimals: format_number with the type's scale
    assert q.canonical(DECIMAL, "x", 7) == "replace(format_number(x, 7), ',', '')"
    assert "date_format" in q.canonical(TIMESTAMP, "x")
    assert "format_string('%.14e'" in q.canonical(FLOAT, "x")


def test_severity_and_reasons():
    assert q.severity([], []) == "0"
    assert q.severity(["f"], ["quarantine"]) == "greatest(0, CASE WHEN f THEN 3 ELSE 0 END)"
    assert q.reasons(["f"], ["r"], prefix="p") == "concat_ws('; ', nullif(p, ''), CASE WHEN f THEN 'r' END)"


def test_trim_uses_spark_regexp_replace():
    assert q.trim_ws("x").startswith("regexp_replace(x, '")
    assert ", 'g')" not in q.trim_ws("x")
