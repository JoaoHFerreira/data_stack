"""Policy tests for .github/: pinning, permissions, timeouts, concurrency, ci-success."""

import re
from pathlib import Path

import pytest
import yaml
from conftest import ROOT

GITHUB = ROOT / ".github"
WORKFLOWS = sorted((GITHUB / "workflows").glob("*.yml"))
ACTIONS = sorted((GITHUB / "actions").glob("*/action.yml"))
USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)(.*)$", re.M)


def load(path: Path):
    return yaml.load(path.read_text(), Loader=yaml.BaseLoader)  # BaseLoader keeps `on` a string key


@pytest.mark.parametrize("path", WORKFLOWS + ACTIONS, ids=lambda p: str(p.relative_to(ROOT)))
def test_remote_actions_are_sha_pinned_with_version_comment(path):
    for ref, rest in USES_RE.findall(path.read_text()):
        if ref.startswith("./"):
            continue
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), f"{path.name}: {ref} not pinned to a SHA"
        assert re.search(r"#\s*v?\d+\.\d+", rest), f"{path.name}: {ref} lacks a '# vX.Y.Z' comment"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_hygiene(path):
    wf = load(path)
    assert "permissions" in wf, f"{path.name}: top-level permissions missing"
    reusable = "workflow_call" in wf["on"]
    if not reusable:
        assert wf["permissions"] in ({}, "{}") or isinstance(wf["permissions"], dict)
    for job_id, job in wf["jobs"].items():
        if "uses" in job:  # caller of a reusable workflow: timeouts live in the callee
            assert "permissions" in job, f"{path.name}:{job_id}: reusable call without permissions"
            continue
        assert "timeout-minutes" in job, f"{path.name}:{job_id}: no timeout-minutes"
        if not reusable:
            assert "permissions" in job, f"{path.name}:{job_id}: no job permissions"
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step.get("with", {}).get("persist-credentials") == "false", (
                    f"{job_id}: persist-credentials"
                )


def test_entry_workflows_have_concurrency():
    for path in WORKFLOWS:
        wf = load(path)
        if "workflow_call" in wf["on"] or path.name == "deploy.yml":
            continue
        assert "concurrency" in wf, path.name


def test_deploys_are_never_cancelled():
    for name in ("cd.yml", "release.yml"):
        assert load(GITHUB / "workflows" / name)["concurrency"]["cancel-in-progress"] == "false"
    apply = load(GITHUB / "workflows" / "_terraform.yml")["jobs"]["apply"]
    assert apply["concurrency"]["cancel-in-progress"] == "false"
    assert apply["environment"]["name"].startswith("aws-")


def test_ci_success_needs_every_job():
    jobs = load(GITHUB / "workflows" / "ci.yml")["jobs"]
    others = set(jobs) - {"ci-success"}
    agg = jobs["ci-success"]
    assert set(agg["needs"]) == others
    assert agg["if"] == "always()"


def test_the_image_job_tests_the_images_it_built():
    steps = load(GITHUB / "workflows" / "_component.yml")["jobs"]["image"]["steps"]
    runs = [step.get("run", "") for step in steps]
    built = next(i for i, run in enumerate(runs) if "build-images.sh" in run)
    tested = next(i for i, run in enumerate(runs) if "test-image" in run)
    services = next(i for i, run in enumerate(runs) if "test-services.sh up" in run)
    assert built < tested
    assert services < tested
    step = steps[tested]
    assert step["env"]["IMAGE_REGISTRY"] == "${{ steps.build.outputs.registry }}"
    assert step["env"]["IMAGE_TAG"] == "${{ steps.build.outputs.tag }}"
    assert "if" not in step, "every component with images has `test-image`: nothing may leave it out"


def test_an_image_is_tested_before_it_is_published():
    """CD and releases build again: the images that are pushed are the ones `test-image` has run."""
    steps = load(GITHUB / "workflows" / "_publish.yml")["jobs"]["build-push"]["steps"]

    def position(what):
        found = [i for i, step in enumerate(steps) if what in step.get("run", "") + step.get("uses", "")]
        assert len(found) == 1, what
        return found[0]

    order = [
        "build-images.sh",
        "scan-image",
        "start-test-services",
        "test-images.sh",
        "docker/login-action",
        "publish-images.sh",
    ]
    assert [position(what) for what in order] == sorted(position(what) for what in order)
    tested, pushed = steps[position("test-images.sh")], steps[position("publish-images.sh")]
    for step in (tested, pushed):
        assert "if" not in step and "continue-on-error" not in step
        assert '"$RUNNER_TEMP/refs.txt"' in step["run"] and "|| true" not in step["run"]
    assert tested["env"]["IMAGE_REGISTRY"] == "${{ steps.build.outputs.registry }}"
    assert tested["env"]["IMAGE_TAG"] == "${{ steps.build.outputs.tag }}"
    assert sum("build-images.sh" in step.get("run", "") for step in steps) == 1, "no second build"


@pytest.mark.parametrize("name", ["cd.yml", "release.yml"])
def test_publishing_gets_what_the_image_tests_need(name):
    given = load(GITHUB / "workflows" / name)["jobs"]["publish"]["with"]
    for key in ("images", "toolchains", "services"):
        assert key in given.get(key, ""), f"{name}: publish is not given the component's {key}"


def test_no_static_cloud_keys():
    for path in WORKFLOWS + ACTIONS:
        text = path.read_text()
        assert "aws-access-key-id" not in text and "AWS_SECRET_ACCESS_KEY: ${{ secrets" not in text, path.name


def test_run_blocks_do_not_interpolate_untrusted_input():
    """Expressions in `run:` are an injection risk: values go through env: instead."""
    for path in WORKFLOWS + ACTIONS:
        doc = load(path)
        jobs = doc.get("jobs", {}) or {"action": {"steps": doc.get("runs", {}).get("steps", [])}}
        for job_id, job in jobs.items():
            for step in job.get("steps", []):
                assert "${{" not in step.get("run", ""), f"{path.name}:{job_id}: expression inside run:"


def test_local_actions_exist():
    for path in WORKFLOWS + ACTIONS:
        for ref, _ in USES_RE.findall(path.read_text()):
            if ref.startswith("./.github/actions/"):
                assert (ROOT / ref / "action.yml").is_file(), ref
            elif ref.startswith("./.github/workflows/"):
                assert (ROOT / ref).is_file(), ref


def test_jobs_log_in_to_the_registry_before_pushing_attestations():
    for path in WORKFLOWS:
        for job_id, job in load(path)["jobs"].items():
            steps = job.get("steps", [])
            pushes = [
                i for i, step in enumerate(steps) if step.get("with", {}).get("push-to-registry") == "true"
            ]
            if not pushes:
                continue
            logins = [i for i, step in enumerate(steps) if "docker/login-action" in step.get("uses", "")]
            assert logins and logins[0] < pushes[0], f"{path.name}:{job_id}: registry login after the push"
            assert "if" not in steps[logins[0]], f"{path.name}:{job_id}: the registry login is conditional"


def test_cache_paths_do_not_use_inputs():
    """`inputs` is empty when a nested composite action saves its cache after the job."""
    for path in ACTIONS:
        for step in load(path)["runs"]["steps"]:
            if step.get("uses", "").startswith("actions/cache@"):
                assert "inputs." not in step["with"]["path"], f"{path.parent.name}: cache path uses inputs"


# GitHub keeps a limited total of caches per repository and drops the least recently used beyond it. A cache
# that a pull request writes is readable by that pull request only, but it pushes out the ones of `main`.
ON_MAIN = "github.ref == 'refs/heads/main'"
ONLY_ON_MAIN = "${{ " + ON_MAIN + " }}"
# A push to main starts CD too, which writes the image cache: CI writes it on its other runs of main.
DOCKER_CACHE_TO = (
    "${{ " + ON_MAIN + " && github.event_name != 'push'"
    " && format('--cache-to type=gha,mode=max,scope={0}', inputs.name) || '' }}"
)
CACHE_ACTIONS = {
    "astral-sh/setup-uv": {"save-cache": ONLY_ON_MAIN, "prune-cache": "true"},
    "Swatinem/rust-cache": {"save-if": ONLY_ON_MAIN},
}


def steps_of(path):
    doc = load(path)
    jobs = doc.get("jobs") or {"action": doc.get("runs", {})}
    return [step for job in jobs.values() for step in job.get("steps", [])]


def test_the_image_cache_is_written_by_runs_of_main_only():
    for path in WORKFLOWS + ACTIONS:
        if path.name == "_publish.yml":  # publishes: only CD and releases call it, see below
            continue
        for step in steps_of(path):
            text = step.get("run", "") + " ".join(step.get("env", {}).values())
            assert "--cache-to" not in text.replace(DOCKER_CACHE_TO, ""), (
                f"{path.name}: writes the image cache on every run"
            )
    callers = {
        path.name
        for path in WORKFLOWS
        for job in load(path)["jobs"].values()
        if job.get("uses", "").endswith("/_publish.yml")
    }
    assert callers == {"cd.yml", "release.yml"}
    for name in callers:
        assert "pull_request" not in load(GITHUB / "workflows" / name)["on"], name


def cache_step_problems(step):
    action = step.get("uses", "").split("@")[0]
    given = step.get("with", {})
    for key, value in CACHE_ACTIONS.get(action, {}).items():
        if given.get(key) != value:
            yield f"{action} needs {key}: {value}"
    # A key that is new in every run is saved in every run.
    per_run = action in ("actions/cache", "actions/cache/save") and "github.run" in given["key"]
    if per_run and (action, step.get("if")) != ("actions/cache/save", ON_MAIN):
        yield f"{given['key']} is saved by every run"


def test_the_other_caches_are_saved_by_runs_of_main_only():
    """The dependency caches and the Trivy database share the limit with the image cache."""
    steps = [(path, step) for path in WORKFLOWS + ACTIONS for step in steps_of(path)]
    problems = [f"{path.parent.name}: {p}" for path, step in steps for p in cache_step_problems(step)]
    assert problems == []
    assert set(CACHE_ACTIONS) <= {step.get("uses", "").split("@")[0] for _, step in steps}
