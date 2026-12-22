#!/usr/bin/env python3
"""Decide which components (and groups) a change affects; emit the CI matrix.

Usage:
    changed_components.py --base <sha> --head <sha>     # git diff base...head
    changed_components.py --files-from changed.txt      # one path per line ("-": stdin)
    changed_components.py --all                         # everything (schedule, dispatch)
    changed_components.py --event-path "$GITHUB_EVENT_PATH" --event-name "$GITHUB_EVENT_NAME"

Options:
    --registry ci/components.toml   registry (default: next to this script)
    --root .                        repository root (component folders are checked there)
    --only a,b                      restrict the result to these components
    --images-only                   keep only components that declare images (CD publish)
    --github-output                 also append the outputs to $GITHUB_OUTPUT
    --summary                       also append a Markdown table to $GITHUB_STEP_SUMMARY

Outputs (printed as JSON on stdout; key=value lines in $GITHUB_OUTPUT):
    matrix      {"include": [<component matrix entry>, ...]}  (affected and present)
    names       ["duckdb-bronze", ...]
    any         "true" when at least one component is affected
    groups      names of the affected [groups.*] path sets, as a JSON list
    images      ["duckdb-bronze", ...]   images of the affected components
    missing     registered components whose folder does not exist (skipped)
    reason      why: "diff", "run_all: <file>", "all: <why>"

Exit codes: 0 ok, 2 usage or registry error.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from registry import DEFAULT_REGISTRY, Component, Registry, RegistryError, load, matches

ZERO_SHA = "0" * 40


@dataclass
class Result:
    components: list[str]
    groups: list[str]
    missing: list[str]
    reason: str
    run_all: bool

    def outputs(self, registry: Registry) -> dict[str, Any]:
        comps = [registry.components[name] for name in self.components]
        return {
            "matrix": {"include": [c.matrix_entry() for c in comps]},
            "names": self.components,
            "any": bool(self.components),
            "groups": self.groups,
            "images": [image for c in comps for image in c.images],
            "missing": self.missing,
            "reason": self.reason,
        }


class DiffUnavailableError(Exception):
    """The base commit is not known (new branch, force push, shallow clone)."""


def git_changed_files(base: str, head: str, cwd: Path) -> list[str]:
    if not base or base == ZERO_SHA:
        raise DiffUnavailableError("no base commit (new branch or first push)")
    for sha in (base, head):
        probe = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=cwd,
            capture_output=True,
            check=False,
        )
        if probe.returncode != 0:
            raise DiffUnavailableError(f"commit {sha} is not in the clone (force push or shallow clone)")
    proc = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}"],
        cwd=cwd,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise DiffUnavailableError(proc.stderr.decode(errors="replace").strip() or "git diff failed")
    return [p for p in proc.stdout.decode().split("\0") if p]


class ChangeDetector:
    """Selects the components and groups of `registry` that a set of changed files affects."""

    def __init__(self, registry: Registry, root: Path) -> None:
        self._registry = registry
        self._root = root

    def detect(
        self,
        files: Iterable[str] | None,
        *,
        all_reason: str | None = None,
        only: list[str] | None = None,
        images_only: bool = False,
    ) -> Result:
        """`files` None (or `all_reason` set) selects everything."""
        enabled = self._registry.enabled()
        missing = sorted(c.name for c in enabled if not (self._root / c.path).is_dir())
        changed, reason = self._changed_and_reason(files, all_reason)
        run_all = changed is None
        selected, groups = self._select_all() if changed is None else self._select_changed(changed)
        if only is not None:
            selected, groups = self._keep_only(selected, only), []
        if images_only:
            selected = {n for n in selected if self._registry.components[n].images}
        order = list(self._registry.components)  # registry order is the display order
        names = [n for n in order if n in selected and n not in missing]
        return Result(components=names, groups=groups, missing=missing, reason=reason, run_all=run_all)

    def _changed_and_reason(
        self, files: Iterable[str] | None, all_reason: str | None
    ) -> tuple[list[str] | None, str]:
        """The changed paths and the reason; None paths when everything runs."""
        if files is None or all_reason is not None:
            return None, f"all: {all_reason}" if all_reason else "all"
        changed = sorted({f.strip().removeprefix("./") for f in files if f.strip()})
        trigger = next((f for f in changed if matches(f, self._registry.run_all)), None)
        if trigger is not None:
            return None, f"run_all: {trigger}"
        return changed, "diff"

    def _select_all(self) -> tuple[set[str], list[str]]:
        return {c.name for c in self._registry.enabled()}, sorted(self._registry.groups)

    def _select_changed(self, changed: list[str]) -> tuple[set[str], list[str]]:
        enabled = self._registry.enabled()
        selected = {c.name for c in enabled if any(matches(f, c.patterns) for f in changed)}
        groups = sorted(
            g.name for g in self._registry.groups.values() if any(matches(f, g.patterns) for f in changed)
        )
        return _with_dependents(self._registry, selected), groups

    def _keep_only(self, selected: set[str], only: list[str]) -> set[str]:
        unknown = sorted(set(only) - set(self._registry.components))
        if unknown:
            raise RegistryError(f"--only: unknown components {unknown}")
        return selected & set(only)


def _with_dependents(registry: Registry, selected: set[str]) -> set[str]:
    result = set(selected)
    changed = True
    while changed:
        changed = False
        for comp in registry.enabled():
            if comp.name not in result and any(dep in result for dep in comp.depends_on):
                result.add(comp.name)
                changed = True
    return result


def event_range(event_name: str, event: dict[str, Any]) -> tuple[str, str] | str:
    """(base, head) for diff-able events, or the reason everything runs."""
    if event_name in {"pull_request", "pull_request_target"}:
        pr = event["pull_request"]
        return pr["base"]["sha"], pr["head"]["sha"]
    if event_name == "merge_group":
        group = event["merge_group"]
        return group["base_sha"], group["head_sha"]
    if event_name == "push":
        return _push_range(event)
    return f"{event_name or 'unknown'} event"


def _push_range(event: dict[str, Any]) -> tuple[str, str] | str:
    if event.get("deleted"):
        return "branch deleted"
    if str(event.get("ref", "")).startswith("refs/tags/"):
        return "tag push"
    before = event.get("before") or ""
    if not before or before == ZERO_SHA:
        return "new branch"
    return before, event["after"]


def _write_github_output(outputs: dict[str, Any]) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        raise RegistryError("--github-output: GITHUB_OUTPUT is not set")
    with open(target, "a", encoding="utf-8") as handle:
        for key, value in outputs.items():
            text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
            handle.write(f"{key}={text}\n")


def _affected_state(comp: Component, result: Result) -> str:
    if not comp.enabled:
        return "disabled"
    if comp.name in result.missing:
        return "folder missing"
    if comp.name in result.components:
        return "**yes**"
    return "no"


def _cell(values: tuple[str, ...]) -> str:
    return ", ".join(values) or "-"


def summary_markdown(registry: Registry, result: Result) -> str:
    lines = [
        "### Affected components",
        "",
        f"Reason: `{result.reason}`",
        "",
        "| component | path | affected | toolchains | services | images |",
        "|---|---|---|---|---|---|",
    ]
    for comp in registry.components.values():
        lines.append(
            f"| `{comp.name}` | `{comp.path}` | {_affected_state(comp, result)} | {_cell(comp.toolchains)} "
            f"| {_cell(comp.services)} | {_cell(comp.images)} |"
        )
    group_names = ", ".join(f"`{g}`" for g in result.groups) or "none"
    lines += ["", f"Groups: {group_names}", ""]
    return "\n".join(lines)


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--base", help="base commit (with --head)")
    source.add_argument("--files-from", help="file with one changed path per line, '-' for stdin")
    source.add_argument("--all", action="store_true", help="select every component")
    source.add_argument("--event-path", help="GitHub event payload ($GITHUB_EVENT_PATH)")
    parser.add_argument("--head", help="head commit (with --base)")
    parser.add_argument("--event-name", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--root", default=".")
    parser.add_argument("--only", help="comma-separated component names to keep")
    parser.add_argument("--images-only", action="store_true")
    parser.add_argument("--github-output", action="store_true")
    parser.add_argument("--summary", action="store_true")
    return parser


def changed_files(args: argparse.Namespace, root: Path) -> tuple[list[str] | None, str | None]:
    """The changed paths named by the arguments, or None and the reason everything runs."""
    if args.all:
        return None, "requested"
    if args.files_from:
        return _read_lines(args.files_from), None
    if args.event_path:
        with open(args.event_path, encoding="utf-8") as handle:
            span = event_range(args.event_name, json.load(handle))
    else:
        span = (args.base, args.head)
    if isinstance(span, str):
        return None, span
    try:
        return git_changed_files(span[0], span[1], root), None
    except DiffUnavailableError as exc:
        return None, str(exc)


def _read_lines(source: str) -> list[str]:
    if source == "-":
        return sys.stdin.read().splitlines()
    with open(source, encoding="utf-8") as handle:
        return handle.read().splitlines()


def _report(args: argparse.Namespace, registry: Registry, result: Result) -> None:
    outputs = result.outputs(registry)
    if args.github_output:
        _write_github_output(outputs)
    if args.summary and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(summary_markdown(registry, result))
    for name in result.missing:
        print(f"::notice title=component folder missing::{name}: skipped (no folder yet)", file=sys.stderr)
    print(json.dumps(outputs, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = _argument_parser()
    args = parser.parse_args(argv)
    if args.base is not None and not args.head:
        parser.error("--base needs --head")
    root = Path(args.root)
    try:
        registry = load(args.registry)
        only = [o.strip() for o in args.only.split(",") if o.strip()] if args.only else None
        files, all_reason = changed_files(args, root)
        result = ChangeDetector(registry, root).detect(
            files, all_reason=all_reason, only=only, images_only=args.images_only
        )
    except (RegistryError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"changed_components: {exc}", file=sys.stderr)
        return 2
    _report(args, registry, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
