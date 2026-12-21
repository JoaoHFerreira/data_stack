#!/usr/bin/env python3
"""Resolve a release tag `<component>/vX.Y.Z[-pre]` into what the release workflow needs.

Usage:
    release_info.py --tag duckdb-bronze/v1.4.0 [--root .] [--registry ...]
                    [--existing-tags-from FILE | (git tags read from --root)]
                    [--require-ancestor origin/main --sha <commit>] [--github-output]

Checks:
  - the tag names a registered, enabled component that has images;
  - the version is semver (X.Y.Z or X.Y.Z-prerelease, no build metadata);
  - the component's version_file (pyproject.toml [project].version or Cargo.toml
    [package].version), when declared and present, holds the same version;
  - with --require-ancestor: the tagged commit is on that ref (releases come from main).

Outputs:
  component   matrix entry of the component (same shape as changed_components.py)
  version     "1.4.0"
  tags        image tags to push: ["1.4.0", "1.4", "1", "latest"]; floating tags only
              when this is the highest release of its line, never for pre-releases
  prerelease  "true" / "false"

Exit codes: 0 ok, 1 check failed, 2 usage or registry error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from registry import DEFAULT_REGISTRY, Registry, RegistryError, load

TAG_RE = re.compile(
    r"^(?P<component>[a-z][a-z0-9-]*[a-z0-9])/v"
    r"(?P<version>(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*))?)$"
)


class ReleaseError(Exception):
    """The tag cannot be released."""


def parse_tag(tag: str) -> dict[str, Any]:
    tag = tag.removeprefix("refs/tags/")
    match = TAG_RE.match(tag)
    if not match:
        raise ReleaseError(
            f"tag {tag!r} is not '<component>/vMAJOR.MINOR.PATCH[-prerelease]' "
            "(e.g. duckdb-bronze/v1.4.0, cdc/v2.0.0-rc.1)"
        )
    return {
        "component": match["component"],
        "version": match["version"],
        "core": (int(match["major"]), int(match["minor"]), int(match["patch"])),
        "prerelease": match["pre"],
    }


def declared_version(path: Path) -> str | None:
    """Version from pyproject.toml ([project]) or Cargo.toml ([package]); None if absent."""
    if not path.is_file():
        return None
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    for table in ("project", "package"):
        version = data.get(table, {}).get("version")
        if isinstance(version, str):
            return version
    return None


def floating_tags(component: str, parsed: dict[str, Any], existing: Iterable[str]) -> list[str]:
    """Image tags for this release: the version, plus MAJOR.MINOR / MAJOR / latest when
    no other stable release of the component is higher in that line."""
    tags = [parsed["version"]]
    if parsed["prerelease"]:
        return tags
    major, minor, _ = parsed["core"]
    stable: list[tuple[int, int, int]] = []
    for tag in existing:
        try:
            other = parse_tag(tag)
        except ReleaseError:
            continue
        if other["component"] == component and not other["prerelease"]:
            stable.append(other["core"])
    core = parsed["core"]
    if all(o <= core for o in stable if o[:2] == (major, minor)):
        tags.append(f"{major}.{minor}")
    if all(o <= core for o in stable if o[0] == major):
        tags.append(f"{major}")
    if all(o <= core for o in stable):
        tags.append("latest")
    return tags


def git_tags(root: Path) -> list[str]:
    proc = subprocess.run(["git", "tag", "--list"], cwd=root, capture_output=True, text=True, check=True)
    return proc.stdout.split()


def is_ancestor(root: Path, sha: str, ref: str) -> bool:
    proc = subprocess.run(
        ["git", "merge-base", "--is-ancestor", sha, ref], cwd=root, capture_output=True, check=False
    )
    if proc.returncode not in (0, 1):
        raise ReleaseError(f"cannot compare {sha} with {ref}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.returncode == 0


def resolve(registry: Registry, tag: str, root: Path, existing: Iterable[str]) -> dict[str, Any]:
    parsed = parse_tag(tag)
    name = parsed["component"]
    comp = registry.components.get(name)
    if comp is None:
        raise ReleaseError(f"tag names unknown component {name!r}; known: {', '.join(registry.components)}")
    if not comp.enabled:
        raise ReleaseError(f"component {name!r} is disabled in the registry")
    if not comp.images:
        raise ReleaseError(f"component {name!r} has no images: nothing to release")
    if comp.version_file:
        found = declared_version(root / comp.path / comp.version_file)
        if found is not None and found != parsed["version"]:
            raise ReleaseError(
                f"{comp.path}/{comp.version_file} says version {found!r} but the tag says "
                f"{parsed['version']!r}: bump the file (in a PR) or fix the tag"
            )
    return {
        "component": comp.matrix_entry(),
        "version": parsed["version"],
        "tags": floating_tags(name, parsed, existing),
        "prerelease": parsed["prerelease"] is not None,
    }


def _existing_tags(args: argparse.Namespace, root: Path) -> list[str]:
    if args.existing_tags_from:
        return Path(args.existing_tags_from).read_text(encoding="utf-8").split()
    return git_tags(root)


def _check_ancestor(root: Path, sha: str | None, required_ref: str | None) -> None:
    if required_ref and not is_ancestor(root, sha, required_ref):
        raise ReleaseError(
            f"commit {sha} is not on {required_ref}: release tags must point at "
            "a commit that went through review on main"
        )


def _append_github_output(target: str, info: dict[str, Any]) -> None:
    with open(target, "a", encoding="utf-8") as handle:
        for key, value in info.items():
            text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
            handle.write(f"{key}={text}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--tag", required=True)
    parser.add_argument("--root", default=".")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--existing-tags-from", help="file with one tag per line (default: git tag --list)")
    parser.add_argument("--require-ancestor", help="ref the tagged commit must be on, e.g. origin/main")
    parser.add_argument("--sha", help="tagged commit (with --require-ancestor)")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        registry = load(args.registry)
    except RegistryError as exc:
        print(f"release_info: {exc}", file=sys.stderr)
        return 2
    try:
        info = resolve(registry, args.tag, root, _existing_tags(args, root))
        if args.require_ancestor and not args.sha:
            parser.error("--require-ancestor needs --sha")
        _check_ancestor(root, args.sha, args.require_ancestor)
    except (ReleaseError, OSError, subprocess.CalledProcessError, tomllib.TOMLDecodeError) as exc:
        print(f"::error title=release::{exc}", file=sys.stderr)
        return 1
    if args.github_output and not os.environ.get("GITHUB_OUTPUT"):
        print("release_info: GITHUB_OUTPUT is not set", file=sys.stderr)
        return 2
    if args.github_output:
        _append_github_output(os.environ["GITHUB_OUTPUT"], info)
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
