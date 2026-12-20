import pytest

from silver_duckdb.naming import (
    escape_partition_value,
    parse_partition_segment,
    partition_segment,
    snake_case,
    unescape_partition_value,
)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("OrderID", "order_id"),
        ("customerName", "customer_name"),
        ("HTTPStatusCode", "http_status_code"),
        ("Preço Unitário (R$)", "preco_unitario_r"),
        ("already_snake", "already_snake"),
        ("Address Line 2", "address_line_2"),
        ("  __x--y__ ", "x_y"),
        ("ÇÃO", "cao"),
    ],
)
def test_snake_case(name, expected):
    assert snake_case(name) == expected


def test_snake_case_empty():
    assert snake_case("***") == ""


def test_partition_escape_roundtrip():
    value = 'a/b:c=d%e?"#'
    escaped = escape_partition_value(value)
    assert escaped == "a%2Fb%3Ac%3Dd%25e%3F%22%23"
    assert unescape_partition_value(escaped) == value


def test_partition_segment_values():
    import datetime as dt

    assert partition_segment("d", dt.date(2026, 1, 2)) == "d=2026-01-02"
    assert partition_segment("b", True) == "b=true"
    assert partition_segment("s", None) == "s=__HIVE_DEFAULT_PARTITION__"
    assert partition_segment("s", "") == "s=__HIVE_DEFAULT_PARTITION__"
    assert parse_partition_segment("s=__HIVE_DEFAULT_PARTITION__") == ("s", None)
    assert parse_partition_segment("c=S%C3%A3o%20Paulo") == ("c", "São Paulo")
    assert parse_partition_segment("plain") is None
