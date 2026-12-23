"""GitHub: a proposal is a branch `portal/<id>` and a pull request to the main branch.

    PORTAL_GITHUB_REPOSITORY   <owner>/<name>. Without it: not connected.
    PORTAL_GITHUB_TOKEN        a fine-grained token for this repository only, that may read and write its
                               "Contents" and "Pull requests", and read its "Actions": without that last one
                               nobody sees the checks. Its owner opens the pull requests.
    PORTAL_GITHUB_BRANCH       the main branch. Default: main
    PORTAL_GITHUB_API          address of the API. Default: https://api.github.com

It only adds: a new branch, a new pull request, and new files on that branch. It never merges, approves or
closes, and removes nothing but a branch that it made a moment ago and that got no pull request. Without the
right "Workflows" GitHub itself refuses a change of the checks.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any

from portal_server.connectors import AwayError, Change, Checks, Proposal, ProposalError
from portal_server.connectors.branches import PREFIX, REQUEST, check_path, is_proposed, is_there, message

log = logging.getLogger("portal_server")

API = "https://api.github.com"
VERSION = "2022-11-28"
TIMEOUT = 5.0
"""Seconds per request."""
DEADLINE = 8.0
"""Seconds for the list of proposals: less than a page waits."""
DOWNLOAD_SECONDS = 30.0
LISTED = 100
"""The newest pull requests of the repository that are looked at. GitHub gives at most 100 at once."""
MOST = 30
GOOD = ("success", "neutral", "skipped")
AT_ONCE = 8
LARGEST = 5_000_000
LARGEST_REPOSITORY = 200_000_000
"""Bytes of an answer, and of all files of the repository."""
UNREADABLE = "The answer of GitHub cannot be read."
REASONS = {
    401: "GitHub refuses the key of the portal.",
    403: "GitHub refuses this with the key of the portal, or the key was used too often.",
    404: "GitHub does not know this repository, or the key of the portal may not see it.",
    422: "GitHub does not accept this request. The log of the portal says why.",
    429: "The key of the portal was used too often. Try again later.",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Another address must never get the key."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


_open = urllib.request.build_opener(_NoRedirect).open


class _AnswerError(AwayError):
    """GitHub answered, and not with what was asked."""

    def __init__(self, code: int, location: str | None = None) -> None:
        super().__init__(REASONS.get(code, f"GitHub answers with an error ({code})."))
        self.code, self.location = code, location


class GitHub:
    title = "GitHub"

    def __init__(self, repository: str, key: str, branch: str, api: str) -> None:
        self._place, self._key, self._main = f"{api}/repos/{repository}", key, branch
        self._repository = repository
        self._files: dict[str, tuple[str, ...]] = {}
        """By commit: what is in one never changes."""

    def base(self, folder: Path) -> str:
        main = self._get(f"/git/ref/heads/{_quoted(self._main)}")
        with _reading():
            version = str(main["object"]["sha"])
        packed = BytesIO(self._packed(version))
        with _reading(), tarfile.open(fileobj=packed) as files:
            files.extractall(folder, members=_unwrapped(files), filter="data")
        return version

    def propose(self, change: Change) -> Proposal:
        branch = PREFIX + change.id
        if self._find(f"/git/ref/heads/{_quoted(branch)}"):
            raise is_proposed(branch)
        for file in change.files:
            check_path(file.path)
            if self._find(f"/contents/{_quoted(file.path)}?ref={change.base}"):
                raise is_there(file.path)
        commit = self._commit(change)
        try:
            self._branch(branch, commit)
            made = self._ask("/pulls", self._pull(change, branch))
        except (AwayError, ProposalError):
            # Also when no answer came: GitHub may have done it. Without its branch a pull request is closed.
            self._take_back(branch, commit)
            raise
        return _proposal(made, tuple(file.path for file in change.files), None)

    def proposals(self) -> list[Proposal]:
        end = time.monotonic() + DEADLINE
        newest = f"/pulls?state=all&sort=created&direction=desc&per_page={LISTED}"
        with _reading():
            ours = [pull for pull in self._get(newest) if self._is_ours(pull)][:MOST]
            with ThreadPoolExecutor(AT_ONCE, "github") as pool:
                checks = pool.map(lambda pull: self._checks_of(pull, end), ours)
                files = list(pool.map(lambda pull: self._files_of(pull, end), ours))
                return [_proposal(*item) for item in zip(ours, files, checks, strict=True)]

    # -------------------------------------------------------------- the parts of a proposal
    def _commit(self, change: Change) -> str:
        """Nobody sees a commit without a branch, and GitHub removes it after a while."""
        before = self._get(f"/git/commits/{change.base}")["tree"]["sha"]
        files = [
            {"path": file.path, "mode": "100644", "type": "blob", "content": file.content}
            for file in change.files
        ]
        tree = self._ask("/git/trees", {"base_tree": before, "tree": files})["sha"]
        commit = {"message": message(change), "tree": tree, "parents": [change.base]}
        return str(self._ask("/git/commits", commit)["sha"])

    def _branch(self, branch: str, commit: str) -> None:
        try:
            self._ask("/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit})
        except _AnswerError as error:
            if error.code != http.HTTPStatus.UNPROCESSABLE_ENTITY:
                raise
            # Somebody was faster.
            raise is_proposed(branch) from None

    def _pull(self, change: Change, branch: str) -> dict[str, str]:
        body = f"{change.body.strip()}\n\n{_mark(change.id)}\n"
        return {"title": change.title, "head": branch, "base": self._main, "body": body}

    def _take_back(self, branch: str, commit: str) -> None:
        """Only the branch of this proposal, not one of the same name that somebody else made."""
        place = _quoted(branch)
        try:
            found = self._find(f"/git/ref/heads/{place}")
            if found and found["object"]["sha"] == commit:
                self._send("DELETE", f"/git/refs/heads/{place}")
        except AwayError:
            log.warning(
                "the branch %s may be on GitHub without a pull request: delete it to ask again", branch
            )

    def _is_ours(self, pull: Any) -> bool:
        """Not one from a copy of the repository: everybody can make that, with every name."""
        head = pull["head"]
        # None: that copy was deleted.
        repository = (head["repo"] or {}).get("full_name", "")
        name = str(head["ref"]).removeprefix(PREFIX)
        if head["ref"] == name or repository.lower() != self._repository.lower():
            return False
        return _mark(name) in (pull["body"] or "")

    def _files_of(self, pull: Any, end: float) -> tuple[str, ...]:
        commit = pull["head"]["sha"]
        if commit not in self._files:
            found = self._get(f"/pulls/{int(pull['number'])}/files?per_page=100", end - time.monotonic())
            self._files[commit] = tuple(str(file["filename"]) for file in found)
        return self._files[commit]

    def _checks_of(self, pull: Any, end: float) -> Checks | None:
        """Those of GitHub Actions: a fine-grained token cannot read the checks of other services."""
        if pull["state"] != "open":
            return None
        asked = f"/actions/runs?event=pull_request&per_page=100&head_sha={_quoted(pull['head']['sha'])}"
        try:
            runs = self._get(asked, end - time.monotonic())["workflow_runs"]
        except _AnswerError:
            # The key may not see them. That is no reason to hide the request itself.
            return None
        # The last run of each workflow counts: somebody may have started it again.
        last = {run["workflow_id"]: run for run in sorted(runs, key=lambda run: run["run_number"])}.values()
        if any(run["status"] == "completed" and run["conclusion"] not in GOOD for run in last):
            return "failed"
        if any(run["status"] != "completed" for run in last):
            return "running"
        return "passed" if last else None

    # -------------------------------------------------------------- the questions
    def _packed(self, version: str) -> bytes:
        """GitHub answers with another address, which gets no key."""
        try:
            return self._send("GET", f"/tarball/{version}", most=LARGEST_REPOSITORY, seconds=DOWNLOAD_SECONDS)
        except _AnswerError as error:
            if not error.location or not _is_safe(error.location):
                raise
            return _read(urllib.request.Request(error.location), DOWNLOAD_SECONDS, LARGEST_REPOSITORY)

    def _get(self, path: str, seconds: float = TIMEOUT) -> Any:
        return self._json("GET", path, None, seconds)

    def _find(self, path: str) -> Any | None:
        try:
            return self._get(path)
        except _AnswerError as error:
            if error.code != http.HTTPStatus.NOT_FOUND:
                raise
            return None

    def _ask(self, path: str, content: Mapping[str, Any]) -> Any:
        return self._json("POST", path, content, TIMEOUT)

    def _json(self, method: str, path: str, content: Mapping[str, Any] | None, seconds: float) -> Any:
        answer = self._send(method, path, content, seconds=seconds)
        with _reading():
            return json.loads(answer)

    def _send(
        self,
        method: str,
        path: str,
        content: Mapping[str, Any] | None = None,
        *,
        seconds: float = TIMEOUT,
        most: int = LARGEST,
    ) -> bytes:
        if not self._key:
            raise AwayError("The portal has no key for GitHub.")
        if seconds <= 0:
            raise AwayError("GitHub does not answer in time.")
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": VERSION,
        }
        body = None if content is None else json.dumps(content).encode()
        request = urllib.request.Request(self._place + path, body, headers, method=method)  # noqa: S310
        return _read(request, min(seconds, DOWNLOAD_SECONDS), most)


def _read(request: urllib.request.Request, seconds: float, most: int) -> bytes:
    try:
        with _open(request, timeout=seconds) as answer:
            content: bytes = answer.read(most + 1)
    except urllib.error.HTTPError as error:
        if error.code not in (404, 302):
            log.warning("GitHub: %s %s", error.code, _said(error))
        raise _AnswerError(error.code, error.headers.get("Location")) from None
    except (OSError, http.client.HTTPException):
        raise AwayError("GitHub does not answer.") from None
    if len(content) > most:
        raise AwayError("The answer of GitHub is too large.")
    return content


def _said(error: urllib.error.HTTPError) -> str:
    """The reason of GitHub, for the log. It repeats nothing of the key."""
    try:
        return str(json.loads(error.read(LARGEST)).get("message", ""))[:200]
    except (OSError, ValueError, AttributeError):
        return ""


class _reading:  # noqa: N801 - used like a function
    """An answer that looks different from what GitHub promises is not a crash."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, _: Any, error: BaseException | None, __: Any) -> None:
        if isinstance(error, (ValueError, TypeError, KeyError, AttributeError, tarfile.TarError, EOFError)):
            log.warning("GitHub: %s in an answer", type(error).__name__)
            raise AwayError(UNREADABLE) from None


def _proposal(pull: Any, files: tuple[str, ...], checks: Checks | None) -> Proposal:
    with _reading():
        link = str(pull["html_url"])
        closed: str = "refused" if pull["state"] == "closed" else "waiting"
        return Proposal(
            id=str(pull["head"]["ref"]).removeprefix(PREFIX),
            title=str(pull["title"]),
            state="accepted" if pull.get("merged_at") else closed,  # type: ignore[arg-type]
            where=str(pull["head"]["ref"]),
            sent=str(pull["created_at"]),
            files=files,
            checks=checks,
            link=link if _is_safe(link) else None,
        )


def _unwrapped(files: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    """GitHub puts everything in one folder, `<owner>-<name>-<version>`."""
    for member in files:
        _, _, name = member.name.partition("/")
        if name:
            yield member.replace(name=name, deep=False)


def _mark(name: str) -> str:
    """Not visible on the page of the pull request."""
    return f"<!-- {REQUEST}: {name} -->"


def _quoted(path: str) -> str:
    return urllib.parse.quote(path)


def _is_safe(address: str) -> bool:
    """https, and http only on this computer: the key and the files go there."""
    parts = urllib.parse.urlsplit(address)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    return "@" not in parts.netloc and (parts.scheme == "https" or (parts.scheme == "http" and local))


def connect(settings: Mapping[str, str], _: Path) -> GitHub | None:
    repository = settings.get("PORTAL_GITHUB_REPOSITORY", "")
    if not repository:
        return None
    api = (settings.get("PORTAL_GITHUB_API") or API).rstrip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII) or not _is_safe(api):
        raise ValueError(
            "PORTAL_GITHUB_REPOSITORY is <owner>/<name>, and PORTAL_GITHUB_API starts with https://"
        )
    branch = settings.get("PORTAL_GITHUB_BRANCH") or "main"
    return GitHub(repository, settings.get("PORTAL_GITHUB_TOKEN", ""), branch, api)
