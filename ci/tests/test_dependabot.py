"""Policy test: .github/dependabot.yml watches every uv project and can reach every chart repository."""

import fnmatch
import os

import pytest
import yaml
from changed_components import ChangeDetector
from conftest import ROOT
from registry import load as load_registry

DEPENDABOT = ROOT / ".github" / "dependabot.yml"
SKIPPED_DIRS = {"node_modules", "target", "__pycache__"}
CHART_FILES = sorted((ROOT / "k8s" / "charts").glob("*/Chart.yaml"))
# On Dependabot's own list of allowed hosts, so it needs no entry under `registries`:
# https://github.com/dependabot/proxy/blob/main/internal/handlers/egress_allowlist_defaults.yaml
ALLOWED_BY_DEPENDABOT = {"https://prometheus-community.github.io/helm-charts"}


def uv_directories() -> list[str]:
    config = yaml.safe_load(DEPENDABOT.read_text())
    return [
        directory
        for update in config["updates"]
        if update["package-ecosystem"] == "uv"
        for directory in update["directories"]
    ]


def uv_projects() -> list[str]:
    """Every directory with a pyproject.toml, as a Dependabot directory ('/' for the root)."""
    projects = []
    for current, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIPPED_DIRS]
        if "pyproject.toml" in files:
            relative = os.path.relpath(current, ROOT)
            projects.append("/" if relative == "." else "/" + relative.replace(os.sep, "/"))
    return sorted(projects)


def test_finds_the_uv_projects():
    assert "/" in uv_projects()  # guards the walk itself: an empty list would pass the test below


@pytest.mark.parametrize("project", uv_projects())
def test_every_uv_project_is_watched_by_dependabot(project):
    patterns = uv_directories()
    assert any(fnmatch.fnmatchcase(project, pattern) for pattern in patterns), (
        f"{project} has a pyproject.toml but no uv entry in .github/dependabot.yml"
    )


@pytest.mark.parametrize("directory", uv_directories())
def test_every_uv_directory_in_dependabot_exists(directory):
    assert (ROOT / directory.lstrip("/")).is_dir(), f"dependabot uv entry {directory} is not a folder"


def chart_repositories() -> list[str]:
    """Every repository that a chart takes a dependency from, without our own `file://` library."""
    return sorted(
        {
            dependency["repository"]
            for chart in CHART_FILES
            for dependency in yaml.safe_load(chart.read_text()).get("dependencies", [])
            if not dependency["repository"].startswith("file://")
        }
    )


def helm_registry_urls() -> set[str]:
    """URLs of the registries that the helm entry of dependabot.yml uses."""
    config = yaml.safe_load(DEPENDABOT.read_text())
    helm = [update for update in config["updates"] if update["package-ecosystem"] == "helm"]
    used = [name for update in helm for name in update.get("registries", [])]
    return {config["registries"][name]["url"] for name in used}


def test_every_helm_registry_has_a_user_and_a_password():
    """Without them Dependabot refuses the whole file. The public JSON schema accepts it."""
    registries = yaml.safe_load(DEPENDABOT.read_text())["registries"]
    incomplete = [
        name
        for name, registry in registries.items()
        if registry["type"] == "helm-registry" and not (registry.get("username") and registry.get("password"))
    ]
    assert not incomplete, f"give {incomplete} a username and a password; a public repository takes any"


def test_finds_the_chart_repositories():
    assert chart_repositories()  # guards the parsing: an empty list would pass the test below


@pytest.mark.parametrize("repository", chart_repositories())
def test_dependabot_can_reach_every_chart_repository(repository):
    assert repository in ALLOWED_BY_DEPENDABOT | helm_registry_urls(), (
        f"Dependabot would block {repository} and report no update: declare it under `registries` in "
        ".github/dependabot.yml and name it in the helm entry"
    )


@pytest.mark.parametrize("chart", CHART_FILES, ids=lambda path: path.parent.name)
def test_a_new_chart_dependency_runs_this_test(chart):
    detector = ChangeDetector(load_registry(), ROOT)
    changed = chart.relative_to(ROOT).as_posix()
    assert "ci" in detector.detect([changed]).components


def test_every_chart_dependency_has_its_checksum():
    """Dependabot raises Chart.yaml only. Without its line here, `make deps` checks no checksum of ours."""
    lock = (ROOT / "k8s" / "scripts" / "deps.lock").read_text().splitlines()
    locked = {tuple(line.split()[:2]) for line in lock if line and not line.startswith("#")}
    wanted = {
        (dependency["name"], dependency["version"])
        for chart in CHART_FILES
        for dependency in yaml.safe_load(chart.read_text()).get("dependencies", [])
        if not dependency["repository"].startswith("file://")
    }
    assert wanted == locked, "k8s/README.md, Upgrades, says how to change k8s/scripts/deps.lock"
