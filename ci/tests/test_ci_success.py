import json

import ci_success
import pytest

# The options of ci.yml; test_ci_strict.py checks that ci.yml uses them.
OPTIONS = [
    "--require=changes,docs",
    "--expect=component=names",
    "--expect=airflow=names:airflow",
    "--may-skip=terraform-plan",
]


def needs(names='["airflow", "cdc"]', **results):
    jobs = dict.fromkeys(("changes", "docs", "component", "airflow", "terraform-plan"), "success")
    jobs |= {job.replace("_", "-"): result for job, result in results.items()}
    everything = {job: {"result": result, "outputs": {}} for job, result in jobs.items() if result}
    if "changes" in everything and names is not None:
        everything["changes"]["outputs"] = {"names": names}
    return everything


def run(monkeypatch, jobs, options=OPTIONS):
    monkeypatch.setenv("NEEDS_JSON", json.dumps(jobs))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return ci_success.main(options)


@pytest.mark.parametrize(
    "jobs",
    [
        needs(),
        needs(terraform_plan="skipped"),
        needs("[]", component="skipped", airflow="skipped"),
        needs('["cdc"]', airflow="skipped"),
    ],
    ids=["all ran", "no plan", "documentation only", "airflow not affected"],
)
def test_passes(monkeypatch, jobs):
    assert run(monkeypatch, jobs) == 0


@pytest.mark.parametrize("job", ["changes", "docs", "component", "airflow", "terraform_plan"])
@pytest.mark.parametrize("result", ["failure", "cancelled", "weird", ""])
def test_a_job_that_failed_was_cancelled_or_is_missing_fails(monkeypatch, job, result):
    assert run(monkeypatch, needs(**{job: result})) == 1


@pytest.mark.parametrize(
    "jobs",
    [
        needs(docs="skipped"),
        needs(changes="skipped"),
        needs(component="skipped"),
        needs(airflow="skipped"),
        needs(None, component="skipped"),
        needs("", component="skipped"),
        needs("{}", component="skipped"),
        {**needs(), "new-job": {"result": "skipped", "outputs": {}}},
    ],
    ids=[
        "required",
        "changes",
        "components affected",
        "airflow affected",
        "no output",
        "empty output",
        "output is no list",
        "job without a rule",
    ],
)
def test_skipped_without_a_reason_fails(monkeypatch, jobs):
    assert run(monkeypatch, jobs) == 1


@pytest.mark.parametrize("raw", ["", "not json", "{}", "[]"])
def test_bad_input(monkeypatch, raw):
    monkeypatch.setenv("NEEDS_JSON", raw)
    assert ci_success.main([]) == 2


@pytest.mark.parametrize("option", ["component", "component=", "=names", "airflow=names:"])
def test_bad_expectation(option):
    with pytest.raises(SystemExit) as error:
        ci_success.main(["--expect", option])
    assert error.value.code == 2


def test_summary_written(monkeypatch, tmp_path):
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("NEEDS_JSON", json.dumps({"changes": {"result": "success"}}))
    assert ci_success.main([]) == 0
    assert "| `changes` | success | ok |" in summary.read_text()
