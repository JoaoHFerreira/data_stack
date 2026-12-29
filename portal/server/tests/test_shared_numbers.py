"""Asking for a number of analytics/metrics: its formula runs only when check_metrics.py accepts the file."""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from portal_server.catalog import read_catalog
from portal_server.connections.query_engine import _made_of, with_shared
from portal_server.questions import Question, QuestionError, Recipe, gold_table
from portal_server.shared_numbers import SharedNumber, agrees

REPOSITORY = Path(__file__).resolve().parents[3]
SALES, DELIVERIES = "gold-commerce-daily-sales", "gold-commerce-delivery-performance"
SHARE = "CAST(sum(on_time) AS double) / nullif(sum(on_time) + sum(late), 0)"
FILE = "analytics/metrics/commerce/on_time_share.yaml"
REFUNDED = """
title: Share refunded
description: An example for this test, with money.
owner: data-team
table: gold/commerce/daily_sales
formula: sum(refund_amount) / nullif(sum(gross_amount), 0)
unit: share
split_by: [day, currency]
rule: docs/business-rules.md#delivery_performance-one-row-per-month-warehouse-and-carrier
"""


@pytest.fixture
def real(tmp_path):
    """The files of this repository that decide, in a copy that a test can break."""
    for folder in ("airflow/dags/domains", "analytics/tables", "analytics/metrics", "analytics/tools"):
        shutil.copytree(REPOSITORY / folder, tmp_path / folder)
    for folder in ("analytics/jobs", "analytics/dashboards", "docs"):
        shutil.copytree(REPOSITORY / folder, tmp_path / folder)
    return tmp_path


def asked(root, table_id):
    table = next(table for table in read_catalog(root)["tables"] if table["id"] == table_id)
    return with_shared(root, gold_table(table), table)


def recipe(table, *measures, groups=(), filters=()):
    return Recipe.model_validate(
        {
            "base": table,
            "measures": [{"operation": kind, "column": f"{table}.{name}"} for kind, name in measures],
            "groups": [{"column": f"{table}.{name}"} for name in groups],
            "filters": [{"column": f"{table}.{name}", "is": "is", "value": value} for name, value in filters],
        }
    )


def test_the_page_names_a_number_and_the_formula_comes_from_the_file(real):
    table, refused = asked(real, DELIVERIES)
    assert refused == []
    question = Question(table, recipe(DELIVERIES, ("shared", "on_time_share"), groups=["carrier"]))
    assert question.result() == (
        f'SELECT\n  "carrier" AS "carrier",\n  ({SHARE}) AS "on_time_share"\n'
        'FROM "lake"."gold_commerce"."delivery_performance"\nGROUP BY 1\nORDER BY 1\nLIMIT 1001'
    )
    assert question.needed == ["on_time_share", "on_time", "late"]
    assert 'sum("late") AS "late"' in question.total(["ups"])


def test_only_the_columns_of_split_by_and_only_names_and_dates(real):
    table, _ = asked(real, DELIVERIES)
    share = ("shared", "on_time_share")
    number = table.shared["on_time_share"]
    assert table.splits_of(number) == ["month", "warehouse_code", "warehouse_name", "carrier"]
    with pytest.raises(QuestionError, match="Split and filter by a name or a date"):
        Question(table, recipe(DELIVERIES, share, groups=["warehouse_id"]))
    path = real / FILE
    path.write_text(path.read_text().replace(", carrier]", "]"))
    table, _ = asked(real, DELIVERIES)
    for choice in ({"groups": ["carrier"]}, {"filters": [("carrier", "ups")]}):
        with pytest.raises(QuestionError, match="Share on time can be split and filtered only by month, w"):
            Question(table, recipe(DELIVERIES, ("sum", "late"), share, **choice))
        Question(table, recipe(DELIVERIES, ("sum", "late"), **choice))


@pytest.mark.parametrize("name", ["gone", "late", "on_time_share) FROM x --", ""])
def test_an_unknown_name_or_a_number_of_another_table_is_refused(real, name):
    table, _ = asked(real, DELIVERIES)
    with pytest.raises(QuestionError, match="cannot be asked of this table"):
        Question(table, recipe(DELIVERIES, ("shared", name)))
    other, _ = asked(real, SALES)
    with pytest.raises(QuestionError, match="cannot be asked of this table"):
        Question(other, recipe(SALES, ("shared", "on_time_share")))
    with pytest.raises(ValidationError):
        measures = [{"operation": "shared", "formula": "1"}]
        Recipe.model_validate({"base": SALES, "measures": measures, "groups": [], "filters": []})


@pytest.mark.parametrize(
    ("formula", "why"),
    [
        ("sum(on_time) / sum(late)", "its file has a mistake: formula: divide by nullif"),
        ("(SELECT 1 FROM silver_commerce.customers)", "its file has a mistake: formula: "),
        ("avg(on_time)", "its file has a mistake: formula: "),
        ("CAST(sum(days_to_deliver_p95) AS double)", "its file has a mistake: formula: "),
    ],
)
def test_a_formula_with_a_mistake_never_runs(real, formula, why):
    path = real / FILE
    assert SHARE in path.read_text()
    path.write_text(path.read_text().replace(SHARE, formula))
    table, (refused,) = asked(real, DELIVERIES)
    assert table.shared == {}
    assert refused["title"] == "Share on time"
    assert refused["why"].startswith(why)


def test_nothing_runs_when_the_files_cannot_be_checked(real):
    (real / "analytics/tools/check_metrics.py").write_text("raise SystemExit(3)")
    table, (refused,) = asked(real, DELIVERIES)
    assert table.shared == {}
    assert "cannot be checked now" in refused["why"]


def test_a_column_that_the_sql_of_the_table_does_not_prove_is_refused(real):
    """A one for each row of the table: the total would depend on how the table is split."""
    path = real / "airflow/dags/domains/commerce/gold/delivery_performance.sql"
    text = path.read_text()
    assert " AS late" in text
    path.write_text(text.replace(" AS late", " + 1 AS late"))
    table, (refused,) = asked(real, DELIVERIES)
    assert table.shared == {}
    assert refused["why"] == "the SQL of the table does not prove that late may be added up"


def test_money_needs_one_currency_whatever_the_unit_says(real):
    (real / "analytics/metrics/commerce/refunded.yaml").write_text(REFUNDED)
    table, refused = asked(real, SALES)
    assert refused == []
    assert table.is_money("refunded")
    refunded = ("shared", "refunded")
    with pytest.raises(QuestionError, match="two currencies"):
        Question(table, recipe(SALES, refunded, groups=["day"]))
    Question(table, recipe(SALES, refunded, groups=["currency"]))
    Question(table, recipe(SALES, refunded, filters=[("currency", "BRL")]))


def number(formula, *columns):
    return SharedNumber("share", "Share", "share", formula, (), columns)


@pytest.mark.parametrize(
    ("sums", "value", "right"),
    [
        ({"on_time": 3, "late": 1}, 0.75, True),
        ({"on_time": 3, "late": 1}, 0.74, False),
        ({"on_time": 0, "late": 4}, 0.0, True),
        ({"on_time": 0, "late": 0}, None, True),
        ({"on_time": 0, "late": 0}, 0.0, False),
        ({"on_time": None, "late": None}, None, True),
        ({"on_time": 3, "late": 1}, None, False),
    ],
)
def test_the_parts_must_give_the_number(sums, value, right):
    share = number(SHARE, "on_time", "late")
    made_of = _made_of(share, {"share": value, **sums})
    assert made_of["agrees"] is right
    assert [(part["column"], part["value"]) for part in made_of["parts"]] == list(sums.items())


def test_an_average_without_an_end_is_no_difference():
    value = number("sum(gross - discount) / nullif(sum(orders), 0)", "gross", "discount", "orders")
    sums = {"gross": Decimal("12.00"), "discount": Decimal("1.00"), "orders": 3}
    # Trino keeps six decimals.
    assert agrees(value, sums, Decimal("3.666667"))
    assert not agrees(value, sums, Decimal("3.67"))


def test_the_rounding_of_the_engine_is_no_difference():
    refunded = number("(sum(a) - sum(b)) / nullif(sum(a + b), 0)", "a", "b")
    assert agrees(refunded, {"a": Decimal("2.00"), "b": Decimal("1.00")}, Decimal("0.333333"))
    assert not agrees(refunded, {"a": Decimal("2.00"), "b": Decimal("1.00")}, Decimal("0.3343"))
