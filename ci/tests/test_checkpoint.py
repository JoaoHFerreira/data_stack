"""scripts/checkpoint.sh in a scratch repository with a linked worktree (never the real one)."""

import os
import subprocess

from conftest import ROOT

SCRIPT = ROOT / "scripts" / "checkpoint.sh"
IDENTITY = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def clean_env():
    # A hook or CI job may export GIT_DIR or GIT_INDEX_FILE: the scratch repository must not see them.
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | IDENTITY


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, env=clean_env(), check=True, capture_output=True, text=True
    ).stdout


def test_save_from_linked_worktree_checkpoints_uncommitted_file(tmp_path):
    repo, worktree = tmp_path / "repo", tmp_path / "worktree"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "tracked.txt").write_text("committed\n")
    git(repo, "add", "tracked.txt")
    git(repo, "commit", "-q", "-m", "first")
    git(repo, "worktree", "add", "-q", "--detach", str(worktree))

    (worktree / "new.txt").write_text("uncommitted in the worktree\n")
    proc = subprocess.run(
        [str(SCRIPT), "save", "from worktree"],
        cwd=worktree,
        env=clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert "saved refs/checkpoints/" in proc.stdout
    assert git(repo, "show", "refs/checkpoints/latest:new.txt") == "uncommitted in the worktree\n"
    assert git(repo, "show", "refs/checkpoints/latest:tracked.txt") == "committed\n"
    # The worktree keeps its file and its index: the save touched neither.
    assert "?? new.txt" in git(worktree, "status", "--porcelain")
