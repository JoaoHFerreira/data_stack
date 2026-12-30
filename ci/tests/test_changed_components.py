import json
import subprocess
import tomllib

import changed_components as cc
import pytest
from conftest import ROOT
from registry import load, parse

REG = parse(
    {
        "schema_version": 1,
        "defaults": {"paths": ["!**/*.md"]},
        "run_all": {"paths": [".github/**", "!**/*.md", "docs/contract.md"]},
        "groups": {"root": {"paths": ["src/**", "main.py"]}},
        "components": {
            "bronze": {
                "path": "p/bronze",
                "images": ["bronze"],
                "paths": ["p/SPEC.md"],
                "toolchains": ["python"],
            },
            "silver": {"path": "p/silver", "images": ["silver"], "services": ["s3"]},
            "conf": {"path": "p/conf", "depends_on": ["silver"]},
            "late": {"path": "p/late"},
            "off": {"path": "p/off", "enabled": False},
        },
    }
)


@pytest.fixture
def root(tmp_path):
    for name in ("bronze", "silver", "conf", "off"):  # "late" has no folder yet
        (tmp_path / "p" / name).mkdir(parents=True)
    return tmp_path


def names(files, root, **kw):
    return cc.ChangeDetector(REG, root).detect(files, **kw).components


def test_component_change(root):
    assert names(["p/bronze/src/x.py"], root) == ["bronze"]


def test_docs_only_change_runs_nothing(root):
    assert names(["p/bronze/README.md", "p/silver/AGENTS.md"], root) == []


def test_reincluded_spec(root):
    assert names(["p/SPEC.md"], root) == ["bronze"]


def test_dependents_are_added(root):
    assert names(["p/silver/x.rs"], root) == ["silver", "conf"]


@pytest.mark.parametrize("engine", ["duckdb", "spark", "rust"])
def test_a_silver_engine_change_runs_the_conformance_suite(engine):
    """On the real registry: the suite is the only check that the engines agree."""
    result = cc.ChangeDetector(load(), ROOT).detect([f"processors/{engine}/silver/src/x"])
    assert {f"{engine}-silver", "silver-conformance"} <= set(result.components)


def test_run_all(root):
    result = cc.ChangeDetector(REG, root).detect(["docs/contract.md"])
    assert result.components == ["bronze", "silver", "conf"]
    assert result.reason == "run_all: docs/contract.md"
    assert result.groups == ["root"]


def test_run_all_ignores_docs_of_github(root):
    assert names([".github/README.md"], root) == []


def test_missing_and_disabled(root):
    result = cc.ChangeDetector(REG, root).detect(None, all_reason="requested")
    assert result.missing == ["late"]
    assert "off" not in result.components and "late" not in result.components


def test_groups(root):
    assert cc.ChangeDetector(REG, root).detect(["main.py"]).groups == ["root"]


def test_only_and_images_only(root):
    assert names(None, root, all_reason="x", only=["conf", "silver"]) == ["silver", "conf"]
    assert names(None, root, all_reason="x", images_only=True) == ["bronze", "silver"]
    with pytest.raises(Exception, match="unknown"):
        names(None, root, all_reason="x", only=["nope"])


def test_outputs_shape(root):
    out = cc.ChangeDetector(REG, root).detect(["p/silver/a"]).outputs(REG)
    assert out["any"] is True
    assert out["images"] == ["silver"]
    leg = out["matrix"]["include"][0]
    assert leg["name"] == "silver" and leg["services"] == ["s3"] and leg["integration_timeout_minutes"] == 30


@pytest.mark.parametrize(
    ("name", "event", "expected"),
    [
        ("pull_request", {"pull_request": {"base": {"sha": "a"}, "head": {"sha": "b"}}}, ("a", "b")),
        ("merge_group", {"merge_group": {"base_sha": "a", "head_sha": "b"}}, ("a", "b")),
        ("push", {"before": "a", "after": "b", "ref": "refs/heads/main"}, ("a", "b")),
        ("push", {"before": "0" * 40, "after": "b", "ref": "refs/heads/x"}, "new branch"),
        ("push", {"ref": "refs/tags/x/v1.0.0", "before": "a", "after": "b"}, "tag push"),
        ("push", {"deleted": True}, "branch deleted"),
        ("schedule", {}, "schedule event"),
    ],
)
def test_event_range(name, event, expected):
    assert cc.event_range(name, event) == expected


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_git_diff_and_cli(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "p" / "bronze").mkdir(parents=True)
    (repo / "p" / "silver").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "ci@example.com")
    git(repo, "config", "user.name", "ci")
    (repo / "p" / "bronze" / "a.py").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    (repo / "p" / "bronze" / "a.py").rename(repo / "p" / "silver" / "a.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "move")
    # --no-renames: a move affects both folders
    assert sorted(cc.git_changed_files("HEAD~1", "HEAD", repo)) == ["p/bronze/a.py", "p/silver/a.py"]
    with pytest.raises(cc.DiffUnavailableError):
        cc.git_changed_files("0" * 40, "HEAD", repo)
    with pytest.raises(cc.DiffUnavailableError):
        cc.git_changed_files("deadbeef" * 5, "HEAD", repo)

    registry = tmp_path / "components.toml"
    registry.write_text(
        'schema_version = 1\n[components.bronze]\npath = "p/bronze"\n[components.silver]\npath = "p/silver"\n'
    )
    out_file = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    code = cc.main(
        [
            "--base",
            "HEAD~1",
            "--head",
            "HEAD",
            "--registry",
            str(registry),
            "--root",
            str(repo),
            "--github-output",
        ]
    )
    assert code == 0
    lines = dict(line.split("=", 1) for line in out_file.read_text().splitlines())
    assert json.loads(lines["names"]) == ["bronze", "silver"]
    assert lines["any"] == "true"
    assert lines["reason"] == "diff"


def test_cli_bad_registry(tmp_path):
    bad = tmp_path / "r.toml"
    bad.write_text("schema_version = 9\n")
    assert cc.main(["--all", "--registry", str(bad)]) == 2


def test_summary_mentions_every_component(root):
    text = cc.summary_markdown(REG, cc.ChangeDetector(REG, root).detect(["p/bronze/x"]))
    for name in ("bronze", "silver", "late", "off"):
        assert f"`{name}`" in text


@pytest.mark.parametrize(
    ("file", "expected"),
    [
        ("e2e/scripts/kind-e2e.sh", {"e2e"}),
        ("e2e/cdc/scripts/kind-cdc-e2e.sh", {"e2e-cdc"}),
        ("e2e/cdc/scripts/install-cdc.sh", {"e2e-cdc", "e2e-observability"}),
        ("e2e/observability/values-observability.yaml", {"e2e-observability"}),
        ("e2e/scripts/kind-lib.sh", {"e2e", "e2e-cdc", "e2e-observability", "portal"}),
        (
            "cdc/applier/src/cdc_applier/sink.py",
            {"cdc", "e2e-cdc", "e2e-observability", "lineage", "quality"},
        ),
        ("e2e/demo/demo.sh", {"e2e", "e2e-cdc"}),
        ("portal/server/src/portal_server/connections/lake.py", {"data-api", "portal", "e2e"}),
        ("portal/server/src/portal_server/connectors/trino.py", {"data-api", "portal", "e2e"}),
        ("portal/server/src/portal_server/bring_in.py", {"data-api", "portal", "e2e"}),
        ("portal/server/src/portal_server/line.py", {"data-api", "portal", "e2e"}),
        ("portal/server/src/portal_server/words.py", {"data-api", "portal"}),
        ("analytics/apis/commerce/sales.yaml", {"analytics", "data-api", "e2e", "portal"}),
    ],
)
def test_batch_cdc_and_observability_run_their_own_end_to_end_test(file, expected):
    assert set(cc.ChangeDetector(load(), ROOT).detect([file]).components) == expected


def test_a_new_trino_version_runs_the_tests_that_ask_trino():
    """lineage starts the Trino of the chart and asks it: nothing else proves its answers about a card."""
    result = cc.ChangeDetector(load(), ROOT).detect(["k8s/charts/trino/values.yaml"])
    assert "lineage" in result.components


def test_a_changed_alert_runs_the_tests_of_the_portal():
    """The portal has a sentence for each alert. A new one without it was found one pull request too late."""
    for file in ("templates/alerts.yaml", "RUNBOOK.md"):
        result = cc.ChangeDetector(load(), ROOT).detect([f"k8s/charts/observability/{file}"])
        assert "portal" in result.components


def uv_path_sources(project):
    """The folders that a pyproject.toml takes a uv path dependency from."""
    uv = tomllib.loads(project.read_text()).get("tool", {}).get("uv", {})
    paths = []
    for source in uv.get("sources", {}).values():
        if "path" in source:
            paths.append((project.parent / source["path"]).resolve())
    return [path.relative_to(ROOT).as_posix() for path in paths]


def path_dependencies():
    """(component, folder) for each uv path dependency of a component's projects."""
    for component in load().enabled():
        for project in (ROOT / component.path).rglob("pyproject.toml"):
            if ".venv" not in project.parts and "node_modules" not in project.parts:
                yield from ((component.name, folder) for folder in uv_path_sources(project))


def test_a_component_is_affected_by_the_code_it_depends_on():
    detector = cc.ChangeDetector(load(), ROOT)
    assert ("portal", "lineage") in set(path_dependencies())
    for name, folder in path_dependencies():
        for file in (f"{folder}/pyproject.toml", f"{folder}/src/package/module.py"):
            assert name in detector.detect([file]).components, f"{file} does not select {name}"
