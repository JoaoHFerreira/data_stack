from pipeline_e2e.datasets import DATASETS, key_differences, records_problem, results_problem
from pipeline_e2e.lake_check import compare_layers


class FakeSource:
    def __init__(self, dropped=()):
        self.dropped = dropped

    def keys(self, dataset, condition):
        return [1, 2, 3] if condition == "TRUE" else [key for key in (1, 2, 3) if key not in self.dropped]


class FakeLake:
    def __init__(self, bronze=(3, 2, 1), silver=(1, 2, 3)):
        self.layers = {"bronze": bronze, "silver": silver}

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
    found = problems(FakeSource(dropped=(3,)), FakeLake(silver=(1, 2)))
    assert found == {(d.name, "silver") for d in DATASETS if d.kept_in_silver == "TRUE"}
    assert ("products", "silver") in found and ("orders", "silver") not in found


def stored_results(**changes):
    rows = [
        {"run_id": "scheduled__1", "target": f"s3://lake/silver/commerce/{d.name}", "status": "ok"}
        for d in DATASETS
    ]
    rows[0].update(changes)
    return rows


def test_quality_results_of_one_good_run_have_no_problem():
    assert results_problem([*stored_results(), *stored_results()]) is None  # a row per rule


def test_quality_results_that_miss_a_job_failed_or_have_no_common_run_are_reported():
    assert "expected one result per silver job" in results_problem([])
    assert "expected one result per silver job" in results_problem(stored_results()[1:])
    assert "status" in results_problem(stored_results(status="failed"))
    assert "scheduled__1" in results_problem(stored_results(run_id="0b3a5b0e-uuid"))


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
