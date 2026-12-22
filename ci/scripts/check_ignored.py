#!/usr/bin/env python3
"""Check that no tracked file is one that .gitignore ignores.

Usage:
    check_ignored.py [--root .]

A file is in this list when it was committed before its ignore rule existed, or was added
with `git add -f`. Such a file is not kept out of Git by the rule, and a fresh clone gets a
local file that nobody meant to share. Prints one line per file, with the fix.

Exit codes: 0 ok, 1 files found, 2 git failed.
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

FIX = (
    "tracked but ignored by .gitignore. Fix: git rm --cached -- {quoted} "
    "(keeps the local file). If it must stay in Git, add a negation (!{path}) to the "
    ".gitignore that ignores it, and say why in that folder's AGENTS.md."
)


def ignored_tracked(root: Path) -> list[str]:
    done = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-ci", "--exclude-standard", "-z"],
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.decode(errors="replace").strip() or "git ls-files failed")
    return [path for path in done.stdout.decode().split("\0") if path]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    try:
        files = ignored_tracked(args.root)
    except RuntimeError as error:
        print(f"check_ignored: {error}", file=sys.stderr)
        return 2
    for path in files:
        print(f"{path}: " + FIX.format(quoted=shlex.quote(path), path=path))
    print(f"check_ignored: {len(files)} tracked file(s) ignored by .gitignore", file=sys.stderr)
    return 1 if files else 0


if __name__ == "__main__":
    sys.exit(main())
