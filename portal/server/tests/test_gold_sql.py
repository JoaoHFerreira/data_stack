"""Which numbers of a gold table may be added up, and what the SQL says they are made of."""

from __future__ import annotations

from pathlib import Path

import pytest

from portal_server.gold_sql import read_totals
from portal_server.pipelines import read_jobs

REPOSITORY = Path(__file__).resolve().parents[3]


def test_the_gold_tables_of_the_repository():
    jobs = {job.target.name: job for job in read_jobs(REPOSITORY).found if job.target.layer == "gold"}
    totals = {name: read_totals(job.query, job.keys) for name, job in jobs.items()}
    assert "average_order_value" not in totals["daily_sales"]
    assert totals["daily_sales"]["net_amount"] == (
        (1, "gross_amount"),
        (-1, "discount_amount"),
        (-1, "refund_amount"),
    )
    assert set(totals["product_sales"]) >= {"units", "item_net_amount"}
    assert set(totals["delivery_performance"]) == {"shipments", "delivered", "on_time", "late"}


@pytest.mark.parametrize(
    "number",
    [
        "sum(amount)",
        "CAST(sum(amount) AS DECIMAL(18, 2))",
        "count(*) FILTER (WHERE paid)",
        "coalesce(sum(amount), 0) - sum(fee)",
        "-sum(amount)",
    ],
)
def test_a_sum_over_the_groups_of_the_table_adds_up(number):
    assert "n" in read_totals(f"SELECT day, {number} AS n FROM orders GROUP BY day", ["day"])


@pytest.mark.parametrize(
    "number",
    [
        "avg(amount)",
        "max(amount)",
        "quantile_cont(amount, 0.95)",
        "count(DISTINCT customer_id)",
        "sum(amount) / count(*)",
        "sum(amount) + 1",
        "coalesce(sum(amount), 1)",
        "sum(sum(amount)) OVER ()",
        "day",
    ],
)
def test_other_numbers_do_not(number):
    assert "n" not in read_totals(f"SELECT day, {number} AS n FROM orders GROUP BY day", ["day"])


def test_a_total_that_several_rows_repeat_does_not_add_up():
    """Each country shows the total of the whole day: added up, the day counts once per country."""
    query = """
        WITH days AS (SELECT day, sum(amount) AS amount FROM orders GROUP BY day),
             countries AS (SELECT day, country, count(*) AS orders FROM orders GROUP BY day, country)
        SELECT c.day, c.country, c.orders, d.amount AS day_amount
        FROM countries AS c JOIN days AS d ON d.day = c.day
    """
    assert read_totals(query, ["day", "country"]) == {"orders": ()}


def test_the_same_step_read_twice_is_not_mistaken_for_one():
    query = """
        WITH days AS (SELECT day, sum(amount) AS amount FROM orders GROUP BY day)
        SELECT a.day, a.amount, b.amount AS other FROM days AS a JOIN days AS b ON b.day < a.day
    """
    assert read_totals(query, ["day"]) == {"amount": ()}


def test_what_cannot_be_followed_is_not_proved():
    for query in (
        "SELECT day, amount FROM orders",
        "SELECT day, amount FROM a JOIN b USING (day)",
        "SELECT day, sum(x) AS amount FROM a GROUP BY day UNION ALL SELECT day, sum(x) FROM b GROUP BY day",
        "WITH a AS (SELECT 1 AS day, 2 AS amount UNION ALL SELECT 2, 3) SELECT day, amount FROM a",
        "not SQL at all (",
    ):
        assert read_totals(query, ["day"]) == {}
    assert read_totals("SELECT sum(x) AS amount FROM a", []) == {}
    assert read_totals("SELECT sum(x) AS amount FROM a", ["day"]) == {}


def test_a_number_made_of_something_that_the_table_does_not_show_has_no_explanation():
    query = "SELECT day, sum(a) AS a, sum(a) - sum(b) AS net FROM t GROUP BY day"
    assert read_totals(query, ["day"]) == {"a": (), "net": ()}
    query = "SELECT day, sum(a) AS a, sum(b) AS b, sum(a) - (sum(b) - sum(a)) AS net FROM t GROUP BY day"
    assert read_totals(query, ["day"])["net"] == ((1, "a"), (-1, "b"), (1, "a"))
