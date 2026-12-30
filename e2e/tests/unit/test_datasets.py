import sqlite3

import pytest

from pipeline_e2e.datasets import DATASETS, key_differences, records_problem, report_problem, results_problem
from pipeline_e2e.gold_check import GOLD_TABLES
from pipeline_e2e.lake_check import check_results, compare_layers


class FakeSource:
    def __init__(self, dropped=()):
        self.dropped = dropped

    def keys(self, dataset, condition):
        if condition == "TRUE":
            return [1, 2, 3]
        rejected = condition.startswith("NOT (")
        return [key for key in (1, 2, 3) if (key in self.dropped) == rejected]


class FakeLake:
    def __init__(self, bronze=(3, 2, 1), silver=(1, 2, 3), quarantine=None):
        self.layers = {"bronze": bronze, "silver": silver, "quarantine": quarantine}

    def keys(self, layer, dataset):
        if self.layers[layer] is None:
            raise FileNotFoundError(dataset.name)
        return list(self.layers[layer])


def problems(source, lake):
    return {(r.dataset, r.layer) for r in compare_layers(source, lake) if r.problem}


def test_same_keys_in_any_order_are_equal():
    assert key_differences([1, 2, 3], [3, 1, 2]) is None


def test_missing_unexpected_and_repeated_keys_are_reported():
    message = key_differences([1, 2, 3], [2, 2, 3, 9])
    assert message == "expected 3 rows, found 4: 1 missing [1], 2 unexpected or repeated [2, 9]"


def test_an_empty_source_is_a_failure():
    assert "no rows" in key_differences([], [])


def test_complete_layers_have_no_problem():
    assert problems(FakeSource(), FakeLake()) == set()


def test_every_missing_dataset_is_reported():
    assert problems(FakeSource(), FakeLake(silver=None)) == {(d.name, "silver") for d in DATASETS}


def test_silver_is_compared_with_the_rows_its_rules_keep():
    found = problems(FakeSource(dropped=(3,)), FakeLake(silver=(1, 2), quarantine=(3,)))
    assert found == {(d.name, "silver") for d in DATASETS if d.kept_in_silver == "TRUE"}
    assert set() < found < {(d.name, "silver") for d in DATASETS}, "the pipeline has both kinds of table"


REJECTING = {(d.name, "quarantine") for d in DATASETS if d.rejects_rows}


def test_a_rejected_row_must_be_in_the_quarantine():
    found = problems(FakeSource(dropped=(3,)), FakeLake(silver=(1, 2)))
    assert found >= REJECTING and ("orders", "quarantine") in REJECTING


def test_a_row_in_the_quarantine_that_no_rule_rejects_is_reported():
    assert problems(FakeSource(), FakeLake(quarantine=(3,))) == REJECTING


NOON, LATER = "2026-12-01 12:00:00.000001", "2026-12-01 12:00:00.000002"
EVENTS = [  # event_id, shipment_id, event_type, event_time
    (1, 7, "in_transit", NOON),
    (2, 7, "in_transit", NOON),  # the same event again: only event_id is new
    (3, 7, "in_transit", LATER),  # a second scan on the way
    (4, 7, "exception", NOON),
    (5, 8, "in_transit", NOON),
    (6, 7, "in_transit", NOON),  # and a third time
    (7, 9, "in_transit", None),  # goes to the quarantine
]
KEPT_EVENTS = (1, 3, 4, 5)


class EventSource:
    """Runs the SQL of the check on real rows; the other tables are left out."""

    def __init__(self):
        self.database = sqlite3.connect(":memory:")
        self.database.execute(
            "CREATE TABLE shipment_events "
            "(event_id INTEGER, shipment_id INTEGER, event_type TEXT, event_time TEXT)"
        )
        self.database.executemany("INSERT INTO shipment_events VALUES (?, ?, ?, ?)", EVENTS)

    def keys(self, dataset, condition):
        if dataset.name != "shipment_events":
            return [1]
        query = f"SELECT {dataset.key} FROM {dataset.table} WHERE {condition}"
        return [key for (key,) in self.database.execute(query)]


def event_problem(silver):
    lake = FakeLake(bronze=[event[0] for event in EVENTS], silver=silver)
    results = compare_layers(EventSource(), lake)
    found = {r.layer: r.problem for r in results if r.dataset == "shipment_events"}
    assert found["bronze"] is None  # bronze keeps the repeats
    return found["silver"]


def test_silver_must_hold_each_shipment_event_once():
    assert event_problem(KEPT_EVENTS) is None


@pytest.mark.parametrize("event_id", KEPT_EVENTS)
def test_a_missing_shipment_event_is_reported(event_id):
    problem = event_problem([key for key in KEPT_EVENTS if key != event_id])
    assert f"1 missing [{event_id}], 0 unexpected" in problem


@pytest.mark.parametrize("event_id", [2, 6, 7])
def test_a_repeated_or_rejected_shipment_event_in_silver_is_reported(event_id):
    assert f"0 missing [], 1 unexpected or repeated [{event_id}]" in event_problem([*KEPT_EVENTS, event_id])


def test_keeping_the_repeat_instead_of_the_first_event_is_reported():
    assert "1 missing [1], 1 unexpected or repeated [2]" in event_problem((2, 3, 4, 5))


TABLES = {"silver": [d.name for d in DATASETS], "gold": [table.name for table in GOLD_TABLES]}


@pytest.fixture(params=TABLES)
def layer(request):
    return request.param


def stored_results(layer, **changes):
    rows = [
        {"run_id": "scheduled__1", "target": f"s3://lake/{layer}/commerce/{name}", "status": "ok"}
        for name in TABLES[layer]
    ]
    rows[0].update(changes)
    return rows


def test_quality_results_of_good_runs_have_no_problem(layer):
    good = stored_results(layer)
    assert results_problem(layer, TABLES[layer], [*good, *good]) is None  # a row per rule
    second = [{**row, "run_id": "by_hand__2"} for row in good]
    assert results_problem(layer, TABLES[layer], [*good, *second]) is None


def test_quality_results_that_miss_a_job_failed_or_have_no_common_run_are_reported(layer):
    def problem(rows):
        return results_problem(layer, TABLES[layer], rows)

    assert "no results" in problem([])
    assert f"expected one per {layer} job" in problem(stored_results(layer)[1:])
    assert "status" in problem(stored_results(layer, status="failed"))
    assert f"expected one per {layer} job" in problem(stored_results(layer, run_id="0b3a5b0e-uuid"))


def test_quality_results_are_read_from_the_folder_of_their_layer(layer):
    class ResultLake:
        def quality_results(self, asked):
            if asked != layer:
                raise FileNotFoundError(f"quality/{asked}")
            return stored_results(asked)

    other = next(name for name in TABLES if name != layer)
    assert check_results(ResultLake(), layer, TABLES[layer]).problem is None
    assert "no quality results in the lake" in check_results(ResultLake(), other, TABLES[other]).problem


def run_records(**result):
    return [
        {
            "job": {"target": {"path": f"s3://lake/silver/commerce/{d.name}"}},
            "result": {"status": "ok", "columns": [{"name": d.key}], **result},
        }
        for d in DATASETS
    ]


def test_run_records_need_a_good_run_of_every_table():
    failed_attempt = run_records(status="failed")[:1]
    assert records_problem("silver", [*failed_attempt, *run_records()]) is None
    assert DATASETS[0].name in records_problem("silver", [*failed_attempt, *run_records()[1:]])
    assert "no record" in records_problem("silver", run_records(columns=[]))
    assert "no record" in records_problem("silver", [])


def column_report(**changes):
    states = {f"{layer}.commerce.{d.name}": "described" for layer in ("bronze", "silver") for d in DATASETS}
    tables = [{"table": table, "status": state} for table, state in (states | changes).items() if state]
    return {"run": "20261221T021700", "tables": tables}


def test_column_reports_that_find_nothing_have_no_problem():
    cdc = {"silver.sales.customers": "not_described"}  # another pipeline: its tables are not compared
    assert report_problem([column_report(), column_report(**cdc)]) is None


def test_column_reports_with_a_finding_or_without_a_table_are_reported():
    assert "no column report" in report_problem([])
    for state in ("differs", "unknown", "not_described", None):
        problem = report_problem([column_report(), column_report(**{"silver.commerce.orders": state})])
        assert "20261221T021700" in problem and "['silver.commerce.orders']" in problem
