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


def test_a_deployment_always_has_an_image_tag():
    """Without one the charts and pipelines ask for the placeholder tags of the values files."""
    manual = load(GITHUB / "workflows" / "deploy.yml")["on"]["workflow_dispatch"]
    assert manual["inputs"]["image-tag"]["required"] == "true"
    steps = load(GITHUB / "workflows" / "_terraform.yml")["jobs"]["apply"]["steps"]
    promote = next(step for step in steps if "promote-images.sh" in step.get("run", ""))
    assert "if" not in promote  # the script refuses an empty tag


def test_ci_success_needs_every_job():
    jobs = load(GITHUB / "workflows" / "ci.yml")["jobs"]
    others = set(jobs) - {"ci-success"}
    agg = jobs["ci-success"]
    assert set(agg["needs"]) == others
    assert agg["if"] == "always()"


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
