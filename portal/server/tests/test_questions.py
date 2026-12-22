"""The choice of a person as SQL. No name and no value that comes from the page may become SQL."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from portal_server.catalog import read_catalog
from portal_server.questions import Question, QuestionError, Recipe, gold_table, values

SALES = "gold-shop-sales"
SQL = """
    WITH totals AS (
        SELECT day, currency, country, email, count(*) AS orders, sum(gross) AS gross, sum(refund) AS refund
        FROM orders GROUP BY day, currency, country, email
    )
    SELECT day, currency, country, email, orders, gross, refund,
           gross - refund AS net, gross / orders AS average
    FROM totals
"""


def column(name, stored, **more):
    return {"name": name, "stored": stored, **more}


def sales(**more):
    columns = [
        column("day", "date", key=True),
        column("currency", "varchar", key=True),
        column("country", "varchar", key=True),
        column("email", "varchar", personal=True),
        column("orders", "bigint"),
        *(column(name, "decimal(18,2)") for name in ("gross", "refund", "net", "average")),
        column("_gold_processed_at", "timestamp"),
    ]
    table = {"id": SALES, "layer": "gold", "path": "gold/shop/sales", "described": True, "sql": SQL}
    return {**table, "columns": columns, **more}


def recipe(numbers=("orders",), groups=(), filters=(), operation="sum"):
    return Recipe.model_validate(
        {
            "base": SALES,
            "measures": [{"operation": operation, "column": f"{SALES}.{name}"} for name in numbers],
            "groups": [{"column": f"{SALES}.{name}", "by": by} for name, by in groups],
            "filters": [
                {"column": f"{SALES}.{name}", "is": sign, "value": value} for name, sign, value in filters
            ],
        }
    )


def question(**choice):
    return Question(gold_table(sales()), recipe(**choice))


def test_a_question():
    asked = question(
        numbers=["net", "orders"],
        groups=[("day", "month"), ("country", None)],
        filters=[("currency", "is", "BRL"), ("day", "at least", "2026-05-01")],
    )
    assert asked.result() == (
        'SELECT\n  date_trunc(\'month\', "day") AS "day_month",\n  "country" AS "country",\n'
        '  sum("net") AS "net",\n  sum("orders") AS "orders"\n'
        'FROM "lake"."gold_shop"."sales"\n'
        "WHERE \"currency\" = 'BRL'\n  AND \"day\" >= DATE '2026-05-01'\n"
        "GROUP BY 1, 2\nORDER BY 1 DESC, 2\nLIMIT 1001"
    )
    behind = (
        "WHERE \"currency\" = 'BRL'\n  AND \"day\" >= DATE '2026-05-01'\n"
        "  AND date_trunc('month', \"day\") = DATE '2026-05-01'\n  AND \"country\" IS NULL"
    )
    assert behind in asked.total(["2026-05-01", None])
    assert behind in asked.rows(["2026-05-01", None])
    assert asked.needed == ["net", "orders", "gross", "refund"]


def test_personal_and_technical_columns_are_never_asked():
    table = gold_table(sales())
    assert table.columns == ("day", "currency", "country", "orders", "gross", "refund", "net", "average")
    assert "email" not in question().rows([])
    for choice in (
        {"numbers": ["email"]},
        {"groups": [("email", None)]},
        {"filters": [("email", "is", "x")]},
    ):
        with pytest.raises(QuestionError, match="cannot be asked"):
            question(**choice)
    with pytest.raises(QuestionError):
        values(table, "email")


def test_a_value_stays_a_value():
    asked = question(filters=[("country", "is", "x' OR 1=1 --")]).result()
    assert "\"country\" = 'x'' OR 1=1 --'\n" in asked
    with pytest.raises(QuestionError, match="year-month-day"):
        question(filters=[("day", "is", "2026-05-01' OR ''='")])
    with pytest.raises(QuestionError, match="cannot be asked"):
        question(groups=[('country" FROM x --', None)])
    with pytest.raises(QuestionError, match="cannot be asked"):
        Question(gold_table(sales()), recipe().model_copy(update={"groups": [_other_table()]}))


def _other_table():
    return Recipe.model_validate(
        {"base": "x", "measures": [], "groups": [{"column": "gold-shop-other.country"}], "filters": []}
    ).groups[0]


def test_two_currencies_are_never_added_up():
    for choice in (
        {},
        {"groups": [("country", None)]},
        {"filters": [("currency", "is not", "USD")]},
    ):
        with pytest.raises(QuestionError, match="two currencies"):
            question(numbers=["net"], **choice)
    question(numbers=["net"], groups=[("currency", None)])
    question(numbers=["net"], filters=[("currency", "is", "BRL")])
    question(numbers=["orders"])


def test_only_totals_that_the_sql_proves():
    for choice in ({"numbers": ["average"]}, {"operation": "average"}, {"operation": "count"}):
        with pytest.raises(QuestionError, match="average of averages"):
            question(**choice)
    with pytest.raises(QuestionError, match="at least one"):
        question(numbers=[])
    with pytest.raises(QuestionError, match="name or a date"):
        question(groups=[("orders", None)])
    with pytest.raises(QuestionError, match="not more or less"):
        question(filters=[("country", "at least", "BR")])
    with pytest.raises(QuestionError, match="does not belong"):
        question(groups=[("country", None)]).rows([])


def test_the_page_cannot_send_sql_or_too_much():
    base = recipe().model_dump(by_alias=True)
    for wrong in (
        {"sql": "DROP TABLE x"},
        {"measures": base["measures"] * 21},
        {"groups": [{"column": f"{SALES}.day", "by": "month', x) --"}]},
        {"filters": [{"column": f"{SALES}.country", "is": "= 1 OR", "value": "x"}]},
        {"filters": [{"column": f"{SALES}.country", "is": "is", "value": "x" * 201}]},
    ):
        with pytest.raises(ValidationError):
            Recipe.model_validate({**base, **wrong})


def test_a_table_that_nobody_described_or_another_layer_is_not_asked(repository):
    assert gold_table(sales(described=False)) is None
    assert gold_table(sales(layer="silver")) is None
    tables = read_catalog(repository)["tables"]
    assert [gold_table(table) for table in tables] == [None] * len(tables), "no gold table is described here"
