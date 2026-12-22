"""Policy test: .github/dependabot.yml watches every uv project of the repository."""

import fnmatch
import os

import pytest
import yaml
from conftest import ROOT

DEPENDABOT = ROOT / ".github" / "dependabot.yml"
SKIPPED_DIRS = {"node_modules", "target", "__pycache__"}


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
