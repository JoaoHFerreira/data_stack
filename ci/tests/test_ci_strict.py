"""Rules that keep ci.yml from passing a bad change: every part runs, and a part that did not run is red.

`problems` checks the workflows that a pull request runs. Each entry of BROKEN is one way to weaken them;
the test applies it to a copy and expects a problem, so a rule that stops working is found too.
"""

import copy
import os
import shlex
import subprocess

import ci_success
import pytest
import yaml
from conftest import ROOT
from registry import load

LIMITS = {"lint": 20, "test-unit": 30}
SETUP_MINUTES = 15
TARGETS = ("lint", "test-unit", "test-integration")
AFTER_FAILED_LINT = "${{ !cancelled() && steps.setup.outcome == 'success' }}"
CONCURRENCY = {
    # One group for a pull request, one for the pushes to main, and one for each other run.
    "group": "ci-${{ github.event.pull_request.number || (github.event_name == 'push' && github.ref) "
    "|| github.run_id }}",
    "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
}
JOB_CONDITIONS = {
    "changes": None,
    "docs": None,
    "hygiene": None,
    "component": "needs.changes.outputs.any == 'true'",
    "airflow": "contains(fromJSON(needs.changes.outputs.names), 'airflow')",
    "ci-success": "always()",
}


def workflows():
    names = ("ci", "_component", "_airflow")
    folder = ROOT / ".github" / "workflows"
    return {n: yaml.load((folder / f"{n}.yml").read_text(), Loader=yaml.BaseLoader) for n in names}


def step(job, name):
    return next(s for s in job["steps"] if s.get("name") == name)


def policy(ci):
    """The rules that ci.yml gives to ci_success.py, read by its own parser."""
    command = shlex.split(step(ci["jobs"]["ci-success"], "Aggregate job results")["run"])
    assert command[:2] == ["python3", "ci/scripts/ci_success.py"]
    return ci_success._argument_parser().parse_args(command[2:])


def problems(flows):
    return [
        *entry_problems(flows["ci"]),
        *component_job_problems(flows["_component"]["jobs"].get("test", {"steps": []})),
        *image_job_problems(flows["_component"]["jobs"].get("image", {"steps": []})),
        *forgiving_problems(flows),
    ]


def entry_problems(ci):
    jobs = ci["jobs"]
    for job, condition in JOB_CONDITIONS.items():
        if job not in jobs or jobs[job].get("if") != condition:
            yield f"{job}: missing, or runs under another condition"
    if set(jobs["ci-success"]["needs"]) != set(jobs) - {"ci-success"}:
        yield "ci-success does not wait for every job"
    options = policy(ci)
    if options.require != {"changes", "docs", "hygiene"}:
        yield "ci-success: a job that always runs is not required"
    expected = {(e.job, e.output, e.name) for e in options.expect}
    if expected != {("component", "names", None), ("airflow", "names", "airflow")}:
        yield "ci-success: a skipped component or airflow job would pass"
    if options.may_skip != {"terraform-plan"}:
        yield "ci-success: another job may be skipped"
    if jobs["component"]["strategy"] != {
        "fail-fast": "false",
        "matrix": "${{ fromJSON(needs.changes.outputs.matrix) }}",
    }:
        yield "component: not one leg for each affected component"
    if ci["concurrency"] != CONCURRENCY:
        yield "concurrency: a run on main could be cancelled, or replaced by another kind of run"
    if jobs["changes"]["outputs"] != {
        name: f"${{{{ steps.detect.outputs.{name} }}}}" for name in ("matrix", "names", "any")
    }:
        yield "changes: an output is missing or renamed"


def component_job_problems(job):
    if "if" in job:
        yield "test: the job is conditional"
    for target in TARGETS:
        yield from target_problems(job["steps"], target)
    names = [s.get("name") or s.get("id") for s in job["steps"]]
    order = ["make lint", "make test-unit", "services", "make test-integration"]
    if [name for name in names if name in order] != order:
        yield "test: the targets run in another order, or the unit tests have the services"
    services = [s.get("if") for s in job["steps"] if s.get("id") == "services"]
    if services != ["inputs.services != '[]'"]:
        yield "test: the services do not always start"


def target_problems(steps, target):
    found = [s for s in steps if s.get("run", "").strip() == f'make -C "$COMPONENT_PATH" {target}']
    if len(found) != 1:
        yield f"test: {target} does not run exactly once"
        return
    if (found[0].get("id"), found[0].get("name")) != (target, f"make {target}"):
        yield f"test: the step of {target} is not called after it"
    if found[0].get("if") != (AFTER_FAILED_LINT if target == "test-unit" else None):
        yield f"test: the step of {target} runs under another condition"


def image_job_problems(job):
    if job.get("if") != "inputs.images != '[]'":
        yield "image: the job runs under another condition"
    for what in ("build-images.sh", "scan-image", "test-image"):
        found = [s for s in job["steps"] if what in s.get("run", "") + s.get("uses", "")]
        if len(found) != 1 or "if" in found[0]:
            yield f"image: {what} does not always run"


def forgiving_problems(flows):
    """Anything that turns a failure into a success."""
    for name, flow in flows.items():
        for job_id, job in flow["jobs"].items():
            for part in (job, *job.get("steps", [])):
                if "continue-on-error" in part or "|| true" in part.get("run", ""):
                    yield f"{name}: {job_id} forgives a failure"


def test_the_workflows_are_strict():
    assert list(problems(workflows())) == []


# ---------------------------------------------------------------------------------- broken copies
def edit_step(name, **changes):
    def apply(flows):
        step(flows["_component"]["jobs"]["test"], name).update(changes)

    return apply


def edit_job(flow, job, **changes):
    def apply(flows):
        flows[flow]["jobs"][job].update(changes)

    return apply


def edit_options(old, new):
    def apply(flows):
        found = step(flows["ci"]["jobs"]["ci-success"], "Aggregate job results")
        assert old in found["run"]
        found["run"] = found["run"].replace(old, new)

    return apply


def drop_step(job, name):
    def apply(flows):
        steps = flows["_component"]["jobs"][job]["steps"]
        steps.remove(step(flows["_component"]["jobs"][job], name))

    return apply


def forget_the_job(job):
    return lambda flows: flows["ci"]["jobs"]["ci-success"]["needs"].remove(job)


def services_first(flows):
    steps = flows["_component"]["jobs"]["test"]["steps"]
    services = next(s for s in steps if s.get("id") == "services")
    steps.remove(services)
    steps.insert(2, services)


BROKEN = {
    "lint may fail": edit_step("make lint", **{"continue-on-error": "true"}),
    "lint result is thrown away": edit_step("make lint", run='make -C "$COMPONENT_PATH" lint || true'),
    "no lint": drop_step("test", "make lint"),
    "no unit tests": drop_step("test", "make test-unit"),
    "no integration tests": drop_step("test", "make test-integration"),
    "integration tests are optional": edit_step("make test-integration", **{"if": "inputs.services != '[]'"}),
    "unit tests are optional": edit_step("make test-unit", **{"if": "success()"}),
    "unit tests have services": services_first,
    "test job is conditional": edit_job("_component", "test", **{"if": "inputs.services != '[]'"}),
    "image tests are gone": drop_step("image", "make test-image"),
    "image job never runs": edit_job("_component", "image", **{"if": "false"}),
    "component may fail": edit_job("ci", "component", **{"continue-on-error": "true"}),
    "component never runs": edit_job("ci", "component", **{"if": "needs.changes.outputs.any == true"}),
    "first red leg stops the others": edit_job(
        "ci", "component", strategy={"matrix": "${{ fromJSON(needs.changes.outputs.matrix) }}"}
    ),
    "docs are conditional": edit_job("ci", "docs", **{"if": "github.event_name == 'push'"}),
    "names is not an output": edit_job(
        "ci", "changes", outputs={"matrix": "${{ steps.detect.outputs.matrix }}"}
    ),
    "ci-success does not know hygiene": forget_the_job("hygiene"),
    "ci-success does not run after a failure": edit_job("ci", "ci-success", **{"if": "success()"}),
    "ci-success accepts a skipped hygiene": edit_options(",hygiene", " --may-skip hygiene"),
    "ci-success accepts skipped components": edit_options("--expect component=names", ""),
    "ci-success accepts skipped jobs": edit_options(
        "--may-skip terraform-plan", "--may-skip component,terraform-plan"
    ),
    "runs on main are cancelled": lambda flows: flows["ci"]["concurrency"].update(
        {"cancel-in-progress": "true"}
    ),
    "a manual run replaces a waiting push": lambda flows: flows["ci"]["concurrency"].update(
        {"group": "ci-${{ github.event.pull_request.number || github.ref }}"}
    ),
}


@pytest.mark.parametrize("name", BROKEN)
def test_a_weaker_workflow_is_found(name):
    flows = copy.deepcopy(workflows())
    BROKEN[name](flows)
    assert list(problems(flows))


# ---------------------------------------------------------------------------------- limits and steps
def test_the_limit_of_the_test_job_covers_its_steps():
    """Otherwise GitHub stops the job before the limit of a target, and nothing says which target was slow."""
    job = workflows()["_component"]["jobs"]["test"]
    limits = {target: step(job, f"make {target}")["timeout-minutes"] for target in TARGETS}
    assert limits.pop("test-integration") == "${{ inputs.integration-timeout-minutes }}"
    assert {target: int(limit) for target, limit in limits.items()} == LIMITS
    longest = max(component.integration_timeout_minutes for component in load().enabled())
    assert sum(LIMITS.values()) + longest + SETUP_MINUTES <= int(job["timeout-minutes"])


def head():
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def run_step(found, env):
    """A `run:` block as GitHub runs it."""
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", found["run"]],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.mark.parametrize(
    ("event", "github_answers", "components", "expected"),
    [
        ("push", "echo {head}", "", "--base {head} --head abc"),
        ("push", "exit 1", "", "--all"),  # GitHub is down: everything runs
        ("push", "", "", "--all"),  # no successful run yet
        ("pull_request", "exit 1", "", "--event-path event.json --event-name pull_request"),
        ("workflow_dispatch", "exit 1", "ci,cdc", "--all --only ci,cdc"),
    ],
)
def test_main_compares_with_its_last_successful_run(fake_bin, event, github_answers, components, expected):
    """GitHub drops a waiting run on main when a newer push arrives; the newer run tests both."""
    commit = head()
    expected = expected.format(head=commit)
    fake_bin("gh", github_answers.format(head=commit))
    fake_bin("python3")
    env = {
        **fake_bin.env,
        "COMPONENTS": components,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_EVENT_PATH": "event.json",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "abc",
    }
    run_step(workflows()["ci"]["jobs"]["changes"]["steps"][-1], env)
    calls = [line for line in fake_bin.log.read_text().splitlines() if line.startswith(("gh", "python3"))]
    script = "python3 ci/scripts/changed_components.py"
    assert calls.pop() == f"{script} {expected} --github-output --summary"
    asked = [call for call in calls if "workflows/ci.yml/runs" in call]
    assert len(asked) == (event == "push")


def test_the_changes_job_may_ask_for_the_last_run():
    changes = workflows()["ci"]["jobs"]["changes"]
    assert changes["permissions"] == {"contents": "read", "actions": "read"}


def test_a_red_job_names_the_target():
    found = step(workflows()["_component"]["jobs"]["test"], "Which target failed")
    assert found["if"] == "failure()"
    outcomes = "lint=failure test-unit=success test-integration=skipped"
    env = {**os.environ, "COMPONENT_PATH": "cdc", "OUTCOMES": outcomes}
    lines = run_step(found, env).stdout.splitlines()
    assert lines == [
        "::error title=lint failed::make -C cdc lint",
        "::notice title=test-integration did not run::cdc: an earlier step failed",
    ]
