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

TOOLCHAINS = frozenset({"python", "rust", "java", "terraform", "helm", "docker"})
SERVICES = frozenset({"postgres", "mysql", "s3"})
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")
IMAGE_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
DEFAULT_REGISTRY = Path(__file__).resolve().parent.parent / "components.toml"

SCHEMA_VERSION = 1
MAX_INTEGRATION_TIMEOUT_MINUTES = 360
TOP_LEVEL_KEYS = frozenset({"schema_version", "defaults", "run_all", "groups", "components"})
GROUP_KEYS = frozenset({"paths", "description"})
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
        "rust_workspace",
        "integration_timeout_minutes",
        "enabled",
    }
)


class RegistryError(ValueError):
    """The registry file is invalid."""


# One glob token: "**/", "**", "*", "?" or a run of literal characters.
_GLOB_TOKEN_RE = re.compile(r"\*\*/|\*\*|\*|\?|[^*?]+")
_WILDCARD_REGEX = {"**": ".*", "*": "[^/]*", "?": "[^/]"}


@functools.lru_cache(maxsize=512)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a path glob (without a leading "!") into an anchored regex.

    `**` matches any number of path segments (including none), `*` any run of
    characters except `/`, `?` one character except `/`. Everything else is literal.
    """
    if not pattern or pattern.startswith("/"):
        raise RegistryError(f"invalid pattern {pattern!r}: must be relative and non-empty")
    return re.compile("".join(_token_regex(pattern, token) for token in _GLOB_TOKEN_RE.finditer(pattern)))


def _token_regex(pattern: str, token: re.Match[str]) -> str:
    text = token.group()
    if text == "**/":
        at_segment_start = token.start() == 0 or pattern[token.start() - 1] == "/"
        # "**/" at a segment start is zero or more directories; elsewhere "**" then "/".
        return "(?:[^/]+/)*" if at_segment_start else ".*/"
    return _WILDCARD_REGEX.get(text) or re.escape(text)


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
    rust_workspace: str | None = None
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
            "rust_workspace": self.rust_workspace or self.path,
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
    return _RegistryParser(data).parse()


class _RegistryParser:
    """Validates the TOML document of ci/components.toml and builds the Registry."""

    def __init__(self, document: dict[str, Any]) -> None:
        self._document = document
        self._groups: dict[str, Group] = {}
        self._components: dict[str, Component] = {}
        self._paths_seen: dict[str, str] = {}
        self._default_paths: tuple[str, ...] = ()

    def parse(self) -> Registry:
        self._check_top_level()
        defaults = self._document.get("defaults", {})
        self._default_paths = _patterns(defaults.get("paths", []), "defaults.paths")
        run_all = _patterns(self._document.get("run_all", {}).get("paths", []), "run_all.paths")
        for name, raw in self._document.get("groups", {}).items():
            self._groups[name] = _parse_group(name, raw)
        for name, raw in self._document.get("components", {}).items():
            self._components[name] = self._parse_component(name, raw)
        _check_cross_references(self._components)
        _check_cycles(self._components)
        return Registry(components=self._components, groups=self._groups, run_all=run_all)

    def _check_top_level(self) -> None:
        if self._document.get("schema_version") != SCHEMA_VERSION:
            raise RegistryError("schema_version must be 1")
        unknown_top = set(self._document) - TOP_LEVEL_KEYS
        if unknown_top:
            raise RegistryError(f"unknown top-level keys: {sorted(unknown_top)}")

    def _parse_component(self, name: str, raw: dict[str, Any]) -> Component:
        where = f"components.{name}"
        self._check_component_name(name, raw, where)
        path = self._claim_path(name, raw.get("path"), where)
        toolchains = _known_values(raw, "toolchains", TOOLCHAINS, where)
        services = _known_values(raw, "services", SERVICES, where)
        images = _image_names(raw, where)
        extra = _str_list(raw.get("paths", []), f"{where}.paths")
        depends_on = _str_list(raw.get("depends_on", []), f"{where}.depends_on")
        timeout = _integration_timeout(raw, where)
        java_version = _java_version(raw, where)
        rust_workspace = _rust_workspace(raw, toolchains, where)
        enabled = _enabled(raw, where)
        version_file = _version_file(raw, where)
        patterns = (f"{path}/**", *self._default_paths, *extra)
        _check_patterns(patterns, f"{where}.paths")
        return Component(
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
            rust_workspace=rust_workspace,
            integration_timeout_minutes=timeout,
            enabled=enabled,
            patterns=patterns,
        )

    def _check_component_name(self, name: str, raw: dict[str, Any], where: str) -> None:
        if not NAME_RE.match(name):
            raise RegistryError(f"{where}: invalid name (lowercase letters, digits, dashes)")
        if name in self._groups:
            raise RegistryError(f"{where}: name already used by a group")
        unknown = set(raw) - COMPONENT_KEYS
        if unknown:
            raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")

    def _claim_path(self, name: str, path: Any, where: str) -> str:
        if not isinstance(path, str) or not path or path.startswith(("/", ".")) or path.endswith("/"):
            raise RegistryError(f"{where}.path: a relative folder without leading ./ or trailing /")
        if path in self._paths_seen:
            raise RegistryError(f"{where}.path: {path!r} already used by {self._paths_seen[path]}")
        self._paths_seen[path] = name
        return path


def _patterns(value: Any, where: str) -> tuple[str, ...]:
    patterns = _str_list(value, where)
    _check_patterns(patterns, where)
    return patterns


def _parse_group(name: str, raw: dict[str, Any]) -> Group:
    if not NAME_RE.match(name):
        raise RegistryError(f"groups.{name}: invalid name")
    unknown = set(raw) - GROUP_KEYS
    if unknown:
        raise RegistryError(f"groups.{name}: unknown keys {sorted(unknown)}")
    patterns = _str_list(raw.get("paths", []), f"groups.{name}.paths")
    if not patterns:
        raise RegistryError(f"groups.{name}: paths must not be empty")
    _check_patterns(patterns, f"groups.{name}.paths")
    return Group(name=name, patterns=patterns, description=raw.get("description", ""))


def _known_values(raw: dict[str, Any], key: str, known: frozenset[str], where: str) -> tuple[str, ...]:
    values = _str_list(raw.get(key, []), f"{where}.{key}")
    if bad := set(values) - known:
        raise RegistryError(f"{where}.{key}: unknown {sorted(bad)}; known {sorted(known)}")
    return values


def _image_names(raw: dict[str, Any], where: str) -> tuple[str, ...]:
    images = _str_list(raw.get("images", []), f"{where}.images")
    invalid = [image for image in images if not IMAGE_RE.match(image)]
    if invalid:
        raise RegistryError(f"{where}.images: invalid image name {invalid[0]!r}")
    return images


def _integration_timeout(raw: dict[str, Any], where: str) -> int:
    timeout = raw.get("integration_timeout_minutes", 30)
    is_integer = isinstance(timeout, int) and not isinstance(timeout, bool)
    if not is_integer or not 1 <= timeout <= MAX_INTEGRATION_TIMEOUT_MINUTES:
        raise RegistryError(f"{where}.integration_timeout_minutes: an integer in 1..360")
    return timeout


def _java_version(raw: dict[str, Any], where: str) -> str:
    java_version = raw.get("java_version", "17")
    if isinstance(java_version, int) and not isinstance(java_version, bool):
        java_version = str(java_version)
    if not isinstance(java_version, str):
        raise RegistryError(f"{where}.java_version: a string such as '17'")
    return java_version


def _rust_workspace(raw: dict[str, Any], toolchains: tuple[str, ...], where: str) -> str | None:
    workspace = raw.get("rust_workspace")
    if workspace is None:
        return None
    if not isinstance(workspace, str) or not workspace or workspace.startswith(("/", ".")):
        raise RegistryError(f"{where}.rust_workspace: a relative folder without leading ./")
    if "rust" not in toolchains:
        raise RegistryError(f"{where}.rust_workspace: needs the rust toolchain")
    return workspace


def _enabled(raw: dict[str, Any], where: str) -> bool:
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise RegistryError(f"{where}.enabled: true or false")
    return enabled


def _version_file(raw: dict[str, Any], where: str) -> str | None:
    version_file = raw.get("version_file")
    if version_file is not None and (not isinstance(version_file, str) or not version_file):
        raise RegistryError(f"{where}.version_file: a file name relative to path")
    return version_file


def _check_cross_references(components: dict[str, Component]) -> None:
    image_owners: dict[str, str] = {}
    for comp in components.values():
        _check_dependencies(comp, components)
        for image in comp.images:
            if image in image_owners:
                raise RegistryError(f"image {image!r} declared by {image_owners[image]} and {comp.name}")
            image_owners[image] = comp.name


def _check_dependencies(comp: Component, components: dict[str, Component]) -> None:
    for dep in comp.depends_on:
        if dep not in components:
            raise RegistryError(f"components.{comp.name}.depends_on: unknown component {dep!r}")
        if dep == comp.name:
            raise RegistryError(f"components.{comp.name}.depends_on: depends on itself")


def _check_cycles(components: dict[str, Component]) -> None:
    state: dict[str, str] = {}

    def visit(name: str, trail: list[str]) -> None:
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            cycle = [*trail[trail.index(name) :], name]
            raise RegistryError(f"depends_on cycle: {' -> '.join(cycle)}")
        state[name] = "visiting"
        for dep in components[name].depends_on:
            visit(dep, [*trail, name])
        state[name] = "done"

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
