"""The case catalogue and golden files are consistent (no engine needed)."""

import json
import os

import pytest

from silver_conformance import engines, runner
from silver_conformance.cases import CASES

REQUIRED = {"version", "source", "target"}


def test_names_unique() -> None:
    assert len({c.name for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_case_well_formed(case) -> None:
    assert case.jobs and case.description
    for j in case.jobs:
        assert set(j) >= REQUIRED
        json.dumps(j)  # jobs are passed as --job-json
    for a in case.allowances:
        assert a.engine in engines.ENGINES and a.table in runner.DATASETS and a.golden != a.allowed
    for e in (*case.xfail, *case.engine_golden):
        assert e in engines.ENGINES
    assert not set(case.xfail) & set(case.engine_golden)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_golden_files_exist_and_are_normalised(case) -> None:
    for engine in (None, *case.engine_golden):
        g = runner.load_golden(case, engine)
        assert g is not None, runner.golden_path(case, engine)
        assert g["case"] == case.name and len(g["runs"]) == len(case.jobs)
        assert not runner.check_hashes(case, g), "golden hashes must be the spec hashes"
        for r in g["runs"]:
            assert "wrong_identity" not in r, "the result line contradicts the files it was made from"
            assert "stderr_tail" not in r and "started_at" not in r["result"] and "files" not in r["result"]


@pytest.mark.parametrize("case", [c for c in CASES if c.engine_golden], ids=lambda c: c.name)
def test_engine_golden_differs_from_main(case) -> None:
    main = runner.load_golden(case)
    for engine in case.engine_golden:
        assert runner.diff(main, runner.load_golden(case, engine)), f"{engine} variant is stale: delete it"


def test_no_orphan_golden_files() -> None:
    known = {os.path.basename(runner.golden_path(c, e)) for c in CASES for e in (None, *c.engine_golden)}
    assert set(os.listdir(runner.GOLDEN_DIR)) <= known


def test_engine_selection(monkeypatch) -> None:
    monkeypatch.setenv("ENGINES", "rust, duckdb")
    assert engines.selected() == ["rust", "duckdb"]
    monkeypatch.delenv("ENGINES")
    assert engines.selected() == list(engines.ENGINES)
    assert engines.resolve("oracle")[0] is None
    monkeypatch.setenv("SPARK_SILVER_CMD", "/nonexistent/spark-silver")
    eng, why = engines.resolve("spark")
    assert eng is None and "SPARK_SILVER_CMD" in why
    monkeypatch.setenv("CONFORMANCE_RUNNER", "k8s")
    assert engines.resolve("duckdb")[0] is None
