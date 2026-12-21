import datetime as dt
from decimal import Decimal

import pytest

from silver_duckdb.errors import InvalidJobError
from silver_duckdb.silver_types import (
    DEFAULT_DATE,
    DEFAULT_TIMESTAMP,
    LiteralError,
    SilverType,
    compile_format,
    convert_literal,
    parse_datetime,
    parse_type,
)

UTC = dt.UTC


def test_parse_type():
    assert parse_type("decimal( 12 , 2 )", "x") == SilverType("decimal", 12, 2)
    assert str(parse_type("bigint", "x")) == "bigint"
    for bad in ("integer", "decimal(39,2)", "decimal(5,6)", 3):
        with pytest.raises(InvalidJobError):
            parse_type(bad, "x")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-12-19", dt.datetime(2026, 12, 19, tzinfo=UTC)),
        ("2026-12-19 08:30", dt.datetime(2026, 12, 19, 8, 30, tzinfo=UTC)),
        ("2026-12-19T08:30:15.5Z", dt.datetime(2026, 12, 19, 8, 30, 15, 500000, tzinfo=UTC)),
        ("2026-12-19T08:30:15-03:00", dt.datetime(2026, 12, 19, 11, 30, 15, tzinfo=UTC)),
        ("2026-12-19T08:30:15.1234567+0100", dt.datetime(2026, 12, 19, 7, 30, 15, 123456, tzinfo=UTC)),
        ("2026-12-19 8:30", None),
        ("2026-02-30", None),
        ("2026-12-19 24:00", None),
        ("2026-12-19T00:00+19:00", None),
    ],
)
def test_default_timestamp_grammar(text, expected):
    assert parse_datetime(text, DEFAULT_TIMESTAMP) == expected


def test_default_date_grammar():
    assert parse_datetime("2026-12-19", DEFAULT_DATE) is not None
    assert parse_datetime("2026-12-19 10:00", DEFAULT_DATE) is None


def test_compile_format():
    pattern = compile_format("%d/%m/%Y %H:%M", "timestamp", "f")
    assert pattern.regex == "^([0-9]{1,2})/([0-9]{1,2})/([0-9]{4}) ([0-9]{1,2}):([0-9]{1,2})$"
    assert pattern.group("Y") == 3 and pattern.group("S") is None
    assert parse_datetime("19/12/2026 8:05", pattern) == dt.datetime(2026, 12, 19, 8, 5, tzinfo=UTC)
    assert parse_datetime("31/02/2026 08:30", pattern) is None
    assert compile_format("%Y.%m", "date", "f").regex == r"^([0-9]{4})\.([0-9]{1,2})$"


@pytest.mark.parametrize("fmt", ["%d/%m", "%Y %q", "%Y %Y", "%Y %H", "%Y%"])
def test_compile_format_errors(fmt):
    with pytest.raises(InvalidJobError):
        compile_format(fmt, "date", "f")


def test_convert_literal():
    assert convert_literal(" 42 ", SilverType("int")) == 42
    assert convert_literal("1.235", SilverType("decimal", 5, 2)) == Decimal("1.24")
    assert convert_literal("-1.235", SilverType("decimal", 5, 2)) == Decimal("-1.24")
    assert convert_literal(True, SilverType("string")) == "true"
    assert convert_literal("Y", SilverType("boolean")) is True
    assert convert_literal("2026-01-01", SilverType("date")) == dt.date(2026, 1, 1)
    for value, kind in (
        ("42.0", SilverType("int")),
        ("1e400", SilverType("double")),
        ("1234.5", SilverType("decimal", 5, 2)),
        ("maybe", SilverType("boolean")),
        ("3000000000", SilverType("int")),
    ):
        with pytest.raises(LiteralError):
            convert_literal(value, kind)
