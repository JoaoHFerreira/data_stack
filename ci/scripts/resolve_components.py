"""Resolve the COMPONENTS of the root Makefile against ci/components.toml (via registry.py).

    python3 ci/scripts/resolve_components.py --registry      name=path of every enabled component
    python3 ci/scripts/resolve_components.py NAME_OR_FOLDER  name=path for each argument, or the errors

The root Makefile calls this before any target runs: a name that is not a component
exits with 1, and make stops with a non-zero exit code. Standard library only.
"""

from __future__ import annotations

import difflib
import sys

from registry import DEFAULT_REGISTRY, Component, Registry, RegistryError, load

EMPTY = "COMPONENTS is empty: name at least one component, or leave COMPONENTS out for all of them"


def _key(raw: str) -> str:
    """`./processors/duckdb/bronze/` is the folder `processors/duckdb/bronze`."""
    return raw.removeprefix("./").rstrip("/")


def _lookup(registry: Registry) -> dict[str, Component]:
    """Folders and names, both pointing at their component. A name wins over a folder."""
    by_key = {comp.path: comp for comp in registry.components.values()}
    by_key.update({comp.name: comp for comp in registry.components.values()})
    return by_key


def _unknown(raw: str, keys: list[str]) -> str:
    near = difflib.get_close_matches(_key(raw), keys, n=1)
    if near:
        return f"{raw} is not a component. Did you mean {near[0]}?"
    return f"{raw} is not a component. See the names with: make components"


def resolve(registry: Registry, requested: list[str]) -> tuple[list[str], list[str]]:
    """(`name=path` for each valid argument, one error line per invalid argument)."""
    by_key = _lookup(registry)
    found: list[str] = []
    errors: list[str] = []
    for raw in requested:
        comp = by_key.get(_key(raw))
        if comp is None:
            errors.append(_unknown(raw, sorted(by_key)))
        elif not comp.enabled:
            errors.append(f"{raw} is disabled (enabled = false in ci/components.toml)")
        else:
            found.append(f"{comp.name}={comp.path}")
    return list(dict.fromkeys(found)), errors


def main(argv: list[str]) -> int:
    try:
        registry = load(DEFAULT_REGISTRY)
    except RegistryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if argv == ["--registry"]:
        for comp in registry.enabled():
            print(f"{comp.name}={comp.path}")
        return 0
    if not argv:
        print(EMPTY, file=sys.stderr)
        return 1
    found, errors = resolve(registry, argv)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("\n".join(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
