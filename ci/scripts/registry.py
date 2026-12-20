"""Load and validate ci/components.toml, and match paths against its patterns.

Standard library only (Python >= 3.11 for tomllib): the scripts run on a bare GitHub
runner before any toolchain is installed.
"""

from __future__ import annotations

import functools
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TOOLCHAINS = frozenset({"python", "rust", "java", "terraform", "helm"})
SERVICES = frozenset({"postgres", "mysql", "s3"})
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")
IMAGE_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
DEFAULT_REGISTRY = Path(__file__).resolve().parent.parent / "components.toml"

COMPONENT_KEYS = frozenset(
    {
        "path",
        "description",
        "toolchains",
        "services",
        "images",
        "paths",
        "depends_on",
        "version_file",
        "java_version",
        "integration_timeout_minutes",
        "enabled",
    }
)


class RegistryError(ValueError):
    """The registry file is invalid."""


@functools.lru_cache(maxsize=512)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a path glob (without a leading "!") into an anchored regex.

    `**` matches any number of path segments (including none), `*` any run of
    characters except `/`, `?` one character except `/`. Everything else is literal.
    """
    if not pattern or pattern.startswith("/"):
        raise RegistryError(f"invalid pattern {pattern!r}: must be relative and non-empty")
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        if pattern.startswith("**", i):
            at_segment_start = i == 0 or pattern[i - 1] == "/"
            followed_by_slash = pattern.startswith("**/", i)
            at_end = i + 2 == n
            if at_segment_start and followed_by_slash:
                out.append("(?:[^/]+/)*")  # "**/": zero or more directories
                i += 3
                continue
            if at_segment_start and at_end:
                out.append(".*")  # trailing "**": everything below
                i += 2
                continue
            out.append(".*")
            i += 2
            continue
        char = pattern[i]
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
        i += 1
    return re.compile("".join(out))


def matches(path: str, patterns: list[str] | tuple[str, ...]) -> bool:
    """True when `path` is selected by `patterns` (in order, last match wins)."""
    selected = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        body = pattern[1:] if negated else pattern
        if glob_to_regex(body).fullmatch(path):
            selected = not negated
    return selected


@dataclass(frozen=True)
class Component:
    name: str
    path: str
    description: str = ""
    toolchains: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    images: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    version_file: str | None = None
    java_version: str = "17"
    integration_timeout_minutes: int = 30
    enabled: bool = True
    patterns: tuple[str, ...] = field(default=(), compare=False)

    def matrix_entry(self) -> dict[str, Any]:
        """The JSON object one CI matrix leg receives."""
        return {
            "name": self.name,
            "path": self.path,
            "description": self.description,
            "toolchains": list(self.toolchains),
            "services": list(self.services),
            "images": list(self.images),
            "java_version": self.java_version,
            "integration_timeout_minutes": self.integration_timeout_minutes,
        }


@dataclass(frozen=True)
class Group:
    name: str
    patterns: tuple[str, ...]
    description: str = ""


@dataclass(frozen=True)
class Registry:
    components: dict[str, Component]
    groups: dict[str, Group]
    run_all: tuple[str, ...]

    def enabled(self) -> list[Component]:
        return [c for c in self.components.values() if c.enabled]


def _str_list(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise RegistryError(f"{where}: expected a list of non-empty strings, got {value!r}")
    return tuple(value)


def _check_patterns(patterns: tuple[str, ...], where: str) -> None:
    for pattern in patterns:
        try:
            glob_to_regex(pattern.removeprefix("!"))
        except RegistryError as exc:
            raise RegistryError(f"{where}: {exc}") from None


def parse(data: dict[str, Any]) -> Registry:
    if data.get("schema_version") != 1:
        raise RegistryError("schema_version must be 1")
    unknown_top = set(data) - {"schema_version", "defaults", "run_all", "groups", "components"}
    if unknown_top:
        raise RegistryError(f"unknown top-level keys: {sorted(unknown_top)}")

    defaults = data.get("defaults", {})
    default_paths = _str_list(defaults.get("paths", []), "defaults.paths")
    _check_patterns(default_paths, "defaults.paths")
    run_all = _str_list(data.get("run_all", {}).get("paths", []), "run_all.paths")
    _check_patterns(run_all, "run_all.paths")

    groups: dict[str, Group] = {}
    for name, raw in data.get("groups", {}).items():
        if not NAME_RE.match(name):
            raise RegistryError(f"groups.{name}: invalid name")
        unknown = set(raw) - {"paths", "description"}
        if unknown:
            raise RegistryError(f"groups.{name}: unknown keys {sorted(unknown)}")
        patterns = _str_list(raw.get("paths", []), f"groups.{name}.paths")
        if not patterns:
            raise RegistryError(f"groups.{name}: paths must not be empty")
        _check_patterns(patterns, f"groups.{name}.paths")
        groups[name] = Group(name=name, patterns=patterns, description=raw.get("description", ""))

    components: dict[str, Component] = {}
    paths_seen: dict[str, str] = {}
    for name, raw in data.get("components", {}).items():
        where = f"components.{name}"
        if not NAME_RE.match(name):
            raise RegistryError(f"{where}: invalid name (lowercase letters, digits, dashes)")
        if name in groups:
            raise RegistryError(f"{where}: name already used by a group")
        unknown = set(raw) - COMPONENT_KEYS
        if unknown:
            raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
        path = raw.get("path")
        if not isinstance(path, str) or not path or path.startswith(("/", ".")) or path.endswith("/"):
            raise RegistryError(f"{where}.path: a relative folder without leading ./ or trailing /")
        if path in paths_seen:
            raise RegistryError(f"{where}.path: {path!r} already used by {paths_seen[path]}")
        paths_seen[path] = name
        toolchains = _str_list(raw.get("toolchains", []), f"{where}.toolchains")
        if bad := set(toolchains) - TOOLCHAINS:
            raise RegistryError(f"{where}.toolchains: unknown {sorted(bad)}; known {sorted(TOOLCHAINS)}")
        services = _str_list(raw.get("services", []), f"{where}.services")
        if bad := set(services) - SERVICES:
            raise RegistryError(f"{where}.services: unknown {sorted(bad)}; known {sorted(SERVICES)}")
        images = _str_list(raw.get("images", []), f"{where}.images")
        for image in images:
            if not IMAGE_RE.match(image):
                raise RegistryError(f"{where}.images: invalid image name {image!r}")
        extra = _str_list(raw.get("paths", []), f"{where}.paths")
        depends_on = _str_list(raw.get("depends_on", []), f"{where}.depends_on")
        timeout = raw.get("integration_timeout_minutes", 30)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 360:
            raise RegistryError(f"{where}.integration_timeout_minutes: an integer in 1..360")
        java_version = raw.get("java_version", "17")
        if isinstance(java_version, int) and not isinstance(java_version, bool):
            java_version = str(java_version)
        if not isinstance(java_version, str):
            raise RegistryError(f"{where}.java_version: a string such as '17'")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise RegistryError(f"{where}.enabled: true or false")
        version_file = raw.get("version_file")
        if version_file is not None and (not isinstance(version_file, str) or not version_file):
            raise RegistryError(f"{where}.version_file: a file name relative to path")
        patterns = (f"{path}/**", *default_paths, *extra)
        _check_patterns(patterns, f"{where}.paths")
        components[name] = Component(
            name=name,
            path=path,
            description=raw.get("description", ""),
            toolchains=toolchains,
            services=services,
            images=images,
            paths=extra,
            depends_on=depends_on,
            version_file=version_file,
            java_version=java_version,
            integration_timeout_minutes=timeout,
            enabled=enabled,
            patterns=patterns,
        )

    all_images: dict[str, str] = {}
    for comp in components.values():
        for dep in comp.depends_on:
            if dep not in components:
                raise RegistryError(f"components.{comp.name}.depends_on: unknown component {dep!r}")
            if dep == comp.name:
                raise RegistryError(f"components.{comp.name}.depends_on: depends on itself")
        for image in comp.images:
            if image in all_images:
                raise RegistryError(f"image {image!r} declared by {all_images[image]} and {comp.name}")
            all_images[image] = comp.name
    _check_cycles(components)
    return Registry(components=components, groups=groups, run_all=run_all)


def _check_cycles(components: dict[str, Component]) -> None:
    state: dict[str, int] = {}  # 1 = visiting, 2 = done

    def visit(name: str, trail: list[str]) -> None:
        if state.get(name) == 2:
            return
        if state.get(name) == 1:
            cycle = [*trail[trail.index(name) :], name]
            raise RegistryError(f"depends_on cycle: {' -> '.join(cycle)}")
        state[name] = 1
        for dep in components[name].depends_on:
            visit(dep, [*trail, name])
        state[name] = 2

    for name in components:
        visit(name, [])


def load(path: Path | str = DEFAULT_REGISTRY) -> Registry:
    path = Path(path)
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise RegistryError(f"{path}: {exc}") from None
    try:
        return parse(data)
    except RegistryError as exc:
        raise RegistryError(f"{path}: {exc}") from None
