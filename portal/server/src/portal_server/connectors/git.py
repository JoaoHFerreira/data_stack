"""The copy of the repository on this computer: a proposal is a new branch, `portal/<id>`.

PORTAL_GIT  yes: the portal may make such branches in the copy that it reads (PORTAL_REPOSITORY)

It adds one commit to the branch that is checked out, and only as a new branch: the files that somebody is
editing, their index and the other branches are not touched, and nothing is pushed. A person looks at the
branch, pushes it or merges it. Deleting the branch takes the proposal back.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tarfile
import tempfile
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path, PurePosixPath

from portal_server.connectors import AwayError, Change, Proposal, ProposalError

log = logging.getLogger("portal_server")

BRANCHES = "refs/heads/portal"
MAIN = ("refs/heads/main", "refs/heads/master", "refs/remotes/origin/main", "refs/remotes/origin/master")
WRITTEN_BY = {"NAME": "Data portal", "EMAIL": "data-portal@localhost"}
REQUEST = "Portal-Request"
"""The line in a commit that says that the portal made it."""
NEW = "0" * 40
SECONDS = 20
MOST = 50
AWAY = "The copy of the repository cannot be used as Git. The log of the portal says why."


class LocalGit:
    title = "Git on this computer"

    def __init__(self, repository: Path) -> None:
        self._repository = repository

    def base(self, folder: Path) -> str:
        version = self._git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        packed = self._git("archive", "--format=tar", version)
        with tarfile.open(fileobj=BytesIO(packed)) as files:
            files.extractall(folder, filter="data")
        return version

    def propose(self, change: Change) -> Proposal:
        branch = f"{BRANCHES}/{change.id}"
        if self._has(branch):
            raise ProposalError(
                f"The branch {_short(branch)} proposes this already. Merge it, or delete it to ask again."
            )
        for file in change.files:
            _check_path(file.path)
            if self._has(f"{change.base}:{file.path}"):
                raise ProposalError(f"The file {file.path} exists already, and a request only adds files.")
        commit = self._commit(change)
        try:
            # The last word makes it fail when the branch exists by now.
            self._run("update-ref", branch, commit, NEW)
        except subprocess.CalledProcessError as error:
            log.warning("git update-ref: %s", error.stderr.decode(errors="replace").strip())
            raise ProposalError(f"The branch {_short(branch)} cannot be made.") from None
        found = self._proposal(branch, self._main())
        if found is None:
            raise AwayError(AWAY)
        return found

    def proposals(self) -> list[Proposal]:
        names = self._git(
            "for-each-ref", f"--count={MOST}", "--sort=-creatordate", "--format=%(refname)", BRANCHES
        )
        main = self._main()
        found = [self._proposal(branch, main) for branch in names.decode().split()]
        return sorted((item for item in found if item), key=lambda item: item.sent, reverse=True)

    def _commit(self, change: Change) -> str:
        message = f"{change.title}\n\n{change.body.strip()}\n\n{REQUEST}: {change.id}\n"
        with tempfile.TemporaryDirectory(prefix="portal-git-") as folder:
            index = {"GIT_INDEX_FILE": f"{folder}/index"}
            self._git("read-tree", change.base, more=index)
            for file in change.files:
                blob = self._git("hash-object", "-w", "--stdin", text=file.content).decode().strip()
                self._git("update-index", "--add", "--cacheinfo", f"100644,{blob},{file.path}", more=index)
            tree = self._git("write-tree", more=index).decode().strip()
        return self._git("commit-tree", tree, "-p", change.base, text=message).decode().strip()

    def _proposal(self, branch: str, main: list[str]) -> Proposal | None:
        """None: a branch with such a name that the portal did not make."""
        name = branch.removeprefix(f"{BRANCHES}/")
        about = self._git(
            *(
                "log",
                "-1",
                "--fixed-strings",
                f"--grep={REQUEST}: {name}",
                "--format=%H%x00%cI%x00%s",
                branch,
                "--",
            )
        )
        if not about.strip():
            return None
        commit, sent, title = about.decode(errors="replace").strip().split("\0")
        listed = self._git("diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit).decode()
        files = tuple(file for file in listed.split("\0") if file)
        # Merged as one new commit, the branch itself is not in main: its files are.
        accepted = any(all(self._has(f"{one}:{file}") for file in files) for one in main)
        return Proposal(
            id=name,
            title=title,
            state="accepted" if accepted else "waiting",
            where=_short(branch),
            sent=sent,
            files=files,
        )

    def _main(self) -> list[str]:
        return [name for name in MAIN if self._has(name)]

    def _has(self, name: str) -> bool:
        try:
            self._run("cat-file", "-e", name)
        except subprocess.CalledProcessError:
            return False
        return True

    def _git(self, *arguments: str, text: str = "", more: Mapping[str, str] | None = None) -> bytes:
        try:
            return self._run(*arguments, text=text, more=more)
        except subprocess.CalledProcessError as error:
            log.warning("git %s: %s", arguments[0], error.stderr.decode(errors="replace").strip())
            raise AwayError(AWAY) from None

    def _run(self, *arguments: str, text: str = "", more: Mapping[str, str] | None = None) -> bytes:
        command = ["git", "-C", str(self._repository), "-c", "core.hooksPath=/dev/null", *arguments]
        try:
            done = subprocess.run(
                command,
                input=text.encode(),
                env={**_surroundings(), **(more or {})},
                capture_output=True,
                check=True,
                timeout=SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            log.warning("git %s: %s", arguments[0], type(error).__name__)
            raise AwayError(AWAY) from None
        return done.stdout


def _surroundings() -> dict[str, str]:
    """Not what another Git left there, such as GIT_DIR in a hook, and not the passwords of the portal."""
    kept = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR") if key in os.environ}
    who = {
        f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in WRITTEN_BY.items()
    }
    return {**kept, **who, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"}


def _check_path(path: str) -> None:
    parts = PurePosixPath(path).parts
    if path.startswith("/") or not parts or {"..", ".git"} & {part.lower() for part in parts} or "\n" in path:
        raise ProposalError("A file of this request has a path outside the repository.")


def _short(branch: str) -> str:
    return branch.removeprefix("refs/heads/")


def connect(settings: Mapping[str, str], repository: Path) -> LocalGit | None:
    return LocalGit(repository) if settings.get("PORTAL_GIT", "").lower() in ("yes", "true", "1") else None
