"""What every code host shares: a proposal is a branch `portal/<id>` with one commit that only adds files."""

from __future__ import annotations

from pathlib import PurePosixPath

from portal_server.connectors import Change, ProposalError

PREFIX = "portal/"
REQUEST = "Portal-Request"
"""The line in a commit that says that the portal made it."""


def message(change: Change) -> str:
    return f"{change.title}\n\n{change.body.strip()}\n\n{REQUEST}: {change.id}\n"


def check_path(path: str) -> None:
    parts = PurePosixPath(path).parts
    if path.startswith("/") or not parts or {"..", ".git"} & {part.lower() for part in parts} or "\n" in path:
        raise ProposalError("A file of this request has a path outside the repository.")


def is_there(path: str) -> ProposalError:
    return ProposalError(f"The file {path} exists already, and a request only adds files.")


def is_proposed(branch: str) -> ProposalError:
    return ProposalError(f"The branch {branch} proposes this already. Merge it, or delete it to ask again.")
