from pipeline_e2e.datasets import DATASETS, key_differences, results_problem
from pipeline_e2e.lake_check import compare_layers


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
    assert ("products", "silver") in found and ("orders", "silver") not in found


REJECTING = {(d.name, "quarantine") for d in DATASETS if d.rejects_rows}


def test_a_rejected_row_must_be_in_the_quarantine():
    found = problems(FakeSource(dropped=(3,)), FakeLake(silver=(1, 2)))
    assert found >= REJECTING and ("orders", "quarantine") in REJECTING


def test_a_row_in_the_quarantine_that_no_rule_rejects_is_reported():
    assert problems(FakeSource(), FakeLake(quarantine=(3,))) == REJECTING


def stored_results(**changes):
    rows = [
        {"run_id": "scheduled__1", "target": f"s3://lake/silver/commerce/{d.name}", "status": "ok"}
        for d in DATASETS
    ]
    rows[0].update(changes)
    return rows


def test_quality_results_of_good_runs_have_no_problem():
    assert results_problem([*stored_results(), *stored_results()]) is None  # a row per rule
    second = [{**row, "run_id": "by_hand__2"} for row in stored_results()]
    assert results_problem([*stored_results(), *second]) is None


def test_quality_results_that_miss_a_job_failed_or_have_no_common_run_are_reported():
    assert "no results" in results_problem([])
    assert "expected one per silver job" in results_problem(stored_results()[1:])
    assert "status" in results_problem(stored_results(status="failed"))
    assert "expected one per silver job" in results_problem(stored_results(run_id="0b3a5b0e-uuid"))
