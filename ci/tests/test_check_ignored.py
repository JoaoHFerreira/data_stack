"""ci/scripts/check_ignored.py on small git repositories, and on this one."""

import subprocess
import sys

import check_ignored
import pytest
from conftest import ROOT

SCRIPT = ROOT / "ci" / "scripts" / "check_ignored.py"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("*.env\nbuild/\n!keep.env\n")
    return tmp_path


def add(repo, *paths, force=False):
    for path in paths:
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n")
    git(repo, "add", *(["-f"] if force else []), "--", *paths)


def run(repo):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(repo)], capture_output=True, check=False, text=True
    )


def test_passes_when_no_tracked_file_is_ignored(repo):
    add(repo, "readme.txt", "src/app.py", ".gitignore")
    assert run(repo).returncode == 0


def test_force_added_ignored_file_fails_with_fix(repo):
    add(repo, "airflow/.env", force=True)
    proc = run(repo)
    assert proc.returncode == 1
    assert "airflow/.env: tracked but ignored by .gitignore" in proc.stdout
    assert "git rm --cached -- airflow/.env" in proc.stdout
    assert "!airflow/.env" in proc.stdout


def test_ignored_directory_content_is_reported(repo):
    add(repo, "build/out.o", force=True)
    assert [line.split(":")[0] for line in run(repo).stdout.splitlines()] == ["build/out.o"]


def test_negated_exception_is_not_reported(repo):
    add(repo, "keep.env")
    assert run(repo).returncode == 0


def test_passes_again_after_untracking(repo):
    add(repo, "airflow/.env", force=True)
    assert run(repo).returncode == 1
    git(repo, "rm", "-q", "--cached", "--", "airflow/.env")
    assert run(repo).returncode == 0


def test_quotes_paths_in_the_fix(repo):
    add(repo, "my dir/x.env", force=True)
    assert "git rm --cached -- 'my dir/x.env'" in run(repo).stdout


def test_not_a_repository_is_an_error(tmp_path):
    proc = run(tmp_path)
    assert proc.returncode == 2
    assert "check_ignored:" in proc.stderr


def test_this_repository_is_clean():
    assert check_ignored.ignored_tracked(ROOT) == []
