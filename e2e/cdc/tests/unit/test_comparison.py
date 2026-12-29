"""A wrong copy must be found, and a right one must not be reported."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest

from cdc_e2e.comparison import silver_problem
from cdc_e2e.sources import SourceRows

ID = uuid.uuid4()


def source(*rows):
    return SourceRows(
        key=("id",),
        columns=("id", "amount", "uuid", "at", "document", "tags"),
        json_columns=frozenset({"document"}),
        rows=list(rows),
    )


def source_row(**changes):
    row = {"id": 1, "amount": Decimal("10.10"), "uuid": ID, "document": {"a": [1, 2.5]}, "tags": ["x"]}
    return {**row, "at": dt.datetime(2026, 1, 1, 12, 0, 0, 5), **changes}


def silver_row(**changes):
    """The same row with the types that the applier writes, and one of its own columns."""
    row = {"id": Decimal(1), "amount": Decimal("10.10"), "uuid": str(ID), "tags": ["x"], "_cdc_op": "r"}
    at = dt.datetime(2026, 1, 1, 12, 0, 0, 5, tzinfo=dt.UTC)
    return {**row, "document": '{"a":[1,2.5]}', "at": at, **changes}


def test_the_same_values_in_other_types_are_equal():
    assert silver_problem(source(source_row()), [silver_row()]) is None


def test_a_column_that_stays_in_the_source_must_not_arrive():
    left_out = frozenset({"tags"})
    without = silver_row()
    del without["tags"]
    assert silver_problem(source(source_row()), [without], left_out) is None
    assert silver_problem(source(source_row()), [silver_row()], left_out) == (
        "silver has the columns ['tags'], which should not leave the source"
    )
    assert "no columns ['tag']" in silver_problem(source(source_row()), [without], frozenset({"tag"}))


def test_a_time_in_another_zone_is_the_same_moment():
    zoned = dt.datetime(2026, 1, 1, 9, 0, 0, 5, tzinfo=dt.timezone(dt.timedelta(hours=-3)))
    assert silver_problem(source(source_row(at=zoned)), [silver_row()]) is None


@pytest.mark.parametrize(
    "difference",
    [
        {"amount": Decimal("10.11")},
        {"amount": None},
        {"at": dt.datetime(2026, 1, 1, 12, 0, 0, 6, tzinfo=dt.UTC)},
        {"document": '{"a":[1]}'},
        {"tags": []},
    ],
    ids=lambda difference: next(iter(difference)),
)
def test_a_different_value_is_reported(difference):
    problem = silver_problem(source(source_row()), [silver_row(**difference)])
    assert problem.startswith(f"1 values differ: (1,) {next(iter(difference))}")


def test_missing_unexpected_and_repeated_keys_are_reported():
    rows = [silver_row(), silver_row(), silver_row(id=Decimal(9))]
    problem = silver_problem(source(source_row(), source_row(id=2)), rows)
    assert "1 missing [(2,)]" in problem
    assert "2 unexpected or repeated" in problem


def test_a_column_that_silver_does_not_have_is_reported():
    incomplete = silver_row()
    del incomplete["tags"]
    assert silver_problem(source(source_row()), [incomplete]) == "silver has no columns ['tags']"


def test_empty_tables_are_a_problem():
    assert "nothing was tested" in silver_problem(source(), [])
    assert silver_problem(source(source_row()), []) == "silver has no rows"
