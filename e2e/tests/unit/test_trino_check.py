"""Which clean tables SQL must reach, and which it must not."""

from pipeline_e2e.datasets import DATASETS
from pipeline_e2e.trino_check import compare_clean, has_personal_columns

OPEN = {dataset.name for dataset in DATASETS if not has_personal_columns(dataset)}


class Source:
    def keys(self, dataset, condition):
        return [1, 2, 3]


class Sql:
    def __init__(self, tables=OPEN, keys=(3, 2, 1)):
        self._tables, self._keys = set(tables), list(keys)

    def clean_tables(self):
        return self._tables

    def keys(self, dataset):
        return self._keys


def problems(sql):
    return {name: problem for name, problem in compare_clean(Source(), sql) if problem}


def test_orders_are_closed_and_tables_without_a_person_are_open():
    assert {"order_items", "shipment_events"} <= OPEN and "orders" not in OPEN


def test_all_rows_and_no_personal_table():
    assert problems(Sql()) == {}


def test_a_personal_table_that_sql_reaches():
    assert problems(Sql(OPEN | {"orders"})) == {"orders": "has personal columns, and SQL can read it"}


def test_a_missing_table_and_missing_rows():
    assert problems(Sql(OPEN - {"refunds"})) == {"refunds": "is not there"}
    assert problems(Sql(keys=[1, 2])).keys() == OPEN
