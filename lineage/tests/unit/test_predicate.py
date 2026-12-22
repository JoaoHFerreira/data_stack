from __future__ import annotations

import pytest

from stack_lineage.errors import UnresolvedError
from stack_lineage.predicate import columns_of


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("status <> 'test'", ("status",)),
        ("a BETWEEN 1 AND b OR c IN (1, 2) AND NOT d LIKE 'x%'", ("a", "b", "c", "d")),
        ("coalesce(lower(a), 'x') || trim(b) IS NOT NULL", ("a", "b")),
        ("CASE WHEN a > 1 THEN b ELSE CAST(c AS DECIMAL(10,2)) END = 1", ("a", "b", "c")),
        ("ingest_date >= DATE '2026-12-01' AND ts < TIMESTAMP '2026-12-19 08:30:00'", ("ingest_date", "ts")),
        ("substring(a, 1, 2) = 'x' AND length(a) > round(b, 0) * abs(c)", ("a", "b", "c")),
        ("a = current_user", ("a",)),
        ("1 = 1", ()),
    ],
)
def test_columns(text: str, expected: tuple[str, ...]) -> None:
    assert columns_of(text, None) == expected
    assert columns_of(text, frozenset(expected)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "status =",
        "a) OR (b",
        "a; b",
        '"status" = 1',  # a string in Spark, a column in DuckDB
        "t.a = 1",
        "a.b.c = 1",
        "a[1] = 1",
        "a = (SELECT max(b) FROM t)",
        "my_function(a) = 1",
        "user = a",
        "Status = 'x'",  # upper case: the engines match names differently
        "day = '{{ ds }}'",
        "sum(a) OVER (ORDER BY b) > 1",
    ],
)
def test_unknown(text: str) -> None:
    with pytest.raises(UnresolvedError):
        columns_of(text, None)


def test_a_name_that_is_not_a_column_is_unknown() -> None:
    with pytest.raises(UnresolvedError, match="`b` is not a column"):
        columns_of("a = 1 AND b = 2", frozenset({"a"}))


def test_a_known_column_can_have_any_plain_name() -> None:
    assert columns_of("OrderID > 1", frozenset({"OrderID"})) == ("OrderID",)
