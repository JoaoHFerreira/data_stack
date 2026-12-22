"""Job file: loading and strict validation (``processors/BRONZE_JOB_SPEC.md`` v1).

Everything here is pure: no network, no database, no file other than the job file itself.
All problems in a job are collected and reported together (exit code 2).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final
from urllib.parse import unquote, urlsplit

import yaml

from duckdb_bronze import ENGINE
from duckdb_bronze.errors import JobValidationError

DEFAULT_PORTS: Final = {"postgres": 5432, "mysql": 3306}
MODES: Final = ("overwrite", "append", "error_if_exists")
COMPRESSIONS: Final = ("snappy", "zstd", "gzip", "none")
METADATA_COLUMNS: Final = ("_ingested_at", "_source")

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SIZE = re.compile(r"^\s*\d+(\.\d+)?\s*(b|kb|mb|gb|tb|kib|mib|gib|tib)\s*$", re.IGNORECASE)
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_MISSING: Final = object()
_MAX_TABLE_PARTS: Final = 2  # [schema.]table


@dataclass(frozen=True)
class SourceConfig:
    type: str
    host: str
    port: int
    database: str
    user: str
    password_env: str | None = None
    table: str | None = None
    query: str | None = None
    fetch_size: int | None = None

    @property
    def table_parts(self) -> tuple[str | None, str]:
        """``(schema, table)`` of ``source.table``; schema is ``None`` when not given."""
        if self.table is None:
            raise ValueError("source has no table")
        schema, _, name = self.table.rpartition(".")
        return (schema or None, name)

    @property
    def uri(self) -> str:
        """Value of the ``_source`` metadata column."""
        what = self.table if self.table is not None else "query"
        return f"{self.type}://{self.host}:{self.port}/{self.database}/{what}"


@dataclass(frozen=True)
class LocalLocation:
    path: Path  # absolute, normalised, never "/"


@dataclass(frozen=True)
class S3Location:
    bucket: str
    prefix: str  # no leading or trailing "/", never empty

    @property
    def uri(self) -> str:
        return f"s3://{self.bucket}/{self.prefix}"


Location = LocalLocation | S3Location


@dataclass(frozen=True)
class S3Config:
    endpoint_url: str | None = None
    region: str = "us-east-1"
    allow_http: bool = False


@dataclass(frozen=True)
class TargetConfig:
    path: str  # as written in the job, without a trailing "/"
    location: Location
    mode: str = "overwrite"
    compression: str = "snappy"
    partition_by: tuple[str, ...] = ()
    add_metadata_columns: bool = True
    s3: S3Config = field(default_factory=S3Config)


@dataclass(frozen=True)
class DuckDBOptions:
    """``engine_options.duckdb``. ``None`` means "DuckDB's default"."""

    memory_limit: str | None = None
    threads: int | None = None
    temp_directory: str | None = None
    preserve_insertion_order: bool = True
    row_group_size: int | None = None
    row_groups_per_file: int | None = None
    file_size_bytes: int | str | None = None
    compression_level: int | None = None
    write_partition_columns: bool = False
    mysql_tinyint1_as_boolean: bool = False

    @property
    def splits_files(self) -> bool:
        return self.row_groups_per_file is not None or self.file_size_bytes is not None


@dataclass(frozen=True)
class Job:
    version: int
    source: SourceConfig
    target: TargetConfig
    duckdb: DuckDBOptions = field(default_factory=DuckDBOptions)
    run_log: Location | None = None  # folder of the run records; uses target.s3
    document: Mapping[str, Any] = field(default_factory=dict, repr=False)  # the job as it was given
    other_engines: tuple[str, ...] = ()  # engine_options entries this engine ignores


def load_job_file(path: str) -> Job:
    """Read a YAML or JSON job file (``--job``)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise JobValidationError([f"--job {path}: cannot read the file: {exc}"]) from exc
    fmt = "json" if path.lower().endswith(".json") else "yaml"
    return load_job_text(text, fmt=fmt, origin=f"--job {path}")


def load_job_text(text: str, *, fmt: str = "json", origin: str = "--job-json") -> Job:
    """Parse a job document (``--job-json`` or the content of a ``--job`` file)."""
    try:
        data = _load_json(text) if fmt == "json" else _load_yaml(text)
    except (ValueError, yaml.YAMLError) as exc:
        raise JobValidationError([f"{origin}: not valid {fmt.upper()}: {exc}"]) from exc
    return parse_job(data)


def _load_json(text: str) -> Any:
    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key {key!r}")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=no_duplicates)


class _StrictYamlLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys (PyYAML silently keeps the last one)."""


def _construct_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_StrictYamlLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _load_yaml(text: str) -> Any:
    return yaml.load(text, Loader=_StrictYamlLoader)


class _Section:
    """One mapping of the job: typed getters that record problems; unknown keys are errors."""

    def __init__(self, data: object, path: str, problems: list[str]) -> None:
        self.path = path
        self.problems = problems
        if not isinstance(data, Mapping):
            problems.append(f"{path or 'job'}: expected a mapping, got {_describe(data)}")
            data = {}
        self.data: Mapping[Any, Any] = data
        self._known: set[str] = set()

    def where(self, key: str) -> str:
        return f"{self.path}.{key}" if self.path else key

    def problem(self, key: str, message: str) -> None:
        self.problems.append(f"{self.where(key)}: {message}")

    def names(self) -> list[str]:
        return [str(key) for key in self.data]

    def _raw(self, key: str, required: bool) -> Any:
        self._known.add(key)
        value = self.data.get(key)
        if value is None:
            if required:
                self.problem(key, "required")
            return _MISSING
        return value

    def string(
        self,
        key: str,
        *,
        required: bool = False,
        choices: tuple[str, ...] | None = None,
        pattern: re.Pattern[str] | None = None,
        hint: str = "",
    ) -> str | None:
        value = self._raw(key, required)
        if value is _MISSING:
            return None
        if not isinstance(value, str) or not value.strip():
            self.problem(key, f"expected a non-empty string, got {_describe(value)}")
            return None
        if choices is not None and value not in choices:
            self.problem(key, f"expected one of {', '.join(choices)}, got {value!r}")
            return None
        if pattern is not None and not pattern.match(value):
            self.problem(key, f"{hint or 'invalid value'}, got {value!r}")
            return None
        return value

    def integer(
        self,
        key: str,
        *,
        required: bool = False,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int | None:
        value = self._raw(key, required)
        if value is _MISSING:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            self.problem(key, f"expected an integer, got {_describe(value)}")
            return None
        if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
            bounds = f">= {minimum}" if maximum is None else f"between {minimum} and {maximum}"
            self.problem(key, f"expected an integer {bounds}, got {value}")
            return None
        return value

    def boolean(self, key: str) -> bool | None:
        value = self._raw(key, False)
        if value is _MISSING:
            return None
        if not isinstance(value, bool):
            self.problem(key, f"expected true or false, got {_describe(value)}")
            return None
        return value

    def string_list(self, key: str) -> tuple[str, ...] | None:
        value = self._raw(key, False)
        if value is _MISSING:
            return None
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            self.problem(key, f"expected a list of non-empty strings, got {_describe(value)}")
            return None
        if len(set(value)) != len(value):
            self.problem(key, f"contains duplicates: {value}")
            return None
        return tuple(value)

    def section(self, key: str, *, required: bool = False) -> _Section | None:
        value = self._raw(key, required)
        if value is _MISSING:
            return None
        return _Section(value, self.where(key), self.problems)

    def ignore(self, key: str) -> None:
        self._known.add(key)

    def finish(self) -> None:
        """Report every key that no getter asked for."""
        allowed = ", ".join(sorted(self._known))
        for key in self.data:
            if str(key) not in self._known:
                self.problem(str(key), f"unknown key (allowed here: {allowed})")


def _describe(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, Mapping):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    return f"{type(value).__name__} {value!r}"


def parse_job(data: object) -> Job:
    """Validate a decoded job document and build a :class:`Job` (or raise exit-code-2 error)."""
    problems: list[str] = []
    top = _Section(data, "", problems)

    version = top.integer("version", required=True)
    if version is not None and version != 1:
        top.problem("version", f"only version 1 is supported, got {version}")

    source_section = top.section("source", required=True)
    target_section = top.section("target", required=True)
    source = _parse_source(source_section) if source_section else None
    target = _parse_target(target_section) if target_section else None
    duck, others = _parse_engine_options(top.section("engine_options"), target)
    run_log = _parse_run_log(top.section("run_log"), target)
    top.finish()

    if problems or source is None or target is None or not isinstance(data, Mapping):
        raise JobValidationError(problems or ["job: incomplete"])
    return Job(
        version=1,
        source=source,
        target=target,
        duckdb=duck,
        run_log=run_log,
        document=data,
        other_engines=others,
    )


def _parse_source(sec: _Section) -> SourceConfig | None:
    kind = sec.string("type", required=True, choices=tuple(DEFAULT_PORTS))
    host = sec.string("host", required=True)
    port = sec.integer("port", minimum=1, maximum=65535)
    database = sec.string("database", required=True)
    user = sec.string("user", required=True)
    password_env = sec.string("password_env", pattern=_ENV_NAME, hint="expected an environment variable NAME")
    table = sec.string("table")
    query = sec.string("query")
    fetch_size = sec.integer("fetch_size", minimum=1)
    sec.finish()

    _check_one_relation(sec, table, query)
    table = _validated_table(sec, table)
    query = _normalised_query(sec, query)

    if kind is None or host is None or database is None or user is None:
        return None
    if table is None and not query:
        return None
    return SourceConfig(
        type=kind,
        host=host,
        port=port if port is not None else DEFAULT_PORTS[kind],
        database=database,
        user=user,
        password_env=password_env,
        table=table,
        query=query or None,
        fetch_size=fetch_size,
    )


def _check_one_relation(sec: _Section, table: str | None, query: str | None) -> None:
    if (table is None) == (query is None) and not _has_problem(sec, "table", "query"):
        sec.problems.append(f"{sec.path}: exactly one of 'table' or 'query' is required")


def _validated_table(sec: _Section, table: str | None) -> str | None:
    if table is not None and not _valid_table(table):
        sec.problem("table", f"expected [schema.]table, got {table!r}")
        return None
    return table


def _normalised_query(sec: _Section, query: str | None) -> str | None:
    if query is None:
        return None
    query = query.strip().rstrip(";").rstrip()
    if not query:
        sec.problem("query", "is empty")
    return query


def _has_problem(sec: _Section, *keys: str) -> bool:
    prefixes = tuple(f"{sec.where(key)}:" for key in keys)
    return any(problem.startswith(prefixes) for problem in sec.problems)


def _valid_table(table: str) -> bool:
    parts = table.split(".")
    return len(parts) <= _MAX_TABLE_PARTS and all(part.strip() == part and part for part in parts)


def _parse_target(sec: _Section) -> TargetConfig | None:
    path = sec.string("path", required=True)
    mode = sec.string("mode", choices=MODES)
    compression = sec.string("compression", choices=COMPRESSIONS)
    partition_by = sec.string_list("partition_by")
    add_metadata = sec.boolean("add_metadata_columns")
    s3_section = sec.section("s3")
    s3 = _S3SettingsResolver(s3_section, sec, use_env=(path or "").strip().startswith("s3://")).resolve()
    sec.finish()

    location = _parse_location(path, sec) if path is not None else None
    if location is None or path is None:
        return None
    return TargetConfig(
        path=path.rstrip("/") or path,
        location=location,
        mode=mode or "overwrite",
        compression=compression or "snappy",
        partition_by=partition_by or (),
        add_metadata_columns=True if add_metadata is None else add_metadata,
        s3=s3,
    )


def _parse_run_log(sec: _Section | None, target: TargetConfig | None) -> Location | None:
    if sec is None:
        return None
    path = sec.string("path", required=True)
    sec.finish()
    location = _parse_location(path, sec) if path is not None else None
    if location is None or target is None:
        return None
    if type(location) is not type(target.location):
        sec.problem("path", "must be on the same storage as target.path (both s3:// or both local)")
    elif _inside(location, target.location):
        sec.problem("path", "must be outside target.path, where overwrite would delete it")
    return location


def _inside(location: Location, folder: Location) -> bool:
    if isinstance(location, LocalLocation) and isinstance(folder, LocalLocation):
        return location.path.is_relative_to(folder.path)
    if isinstance(location, S3Location) and isinstance(folder, S3Location):
        return f"{location.uri}/".startswith(f"{folder.uri}/")
    return False


def _parse_location(path: str, sec: _Section) -> Location | None:
    match = _SCHEME.match(path)
    scheme = match.group(1).lower() if match else ""
    if scheme == "s3":
        return _parse_s3_location(path, sec)
    if scheme == "file":
        parts = urlsplit(path)
        if parts.netloc not in ("", "localhost"):
            sec.problem("path", f"file:// URIs must be local (file:///path), got {path!r}")
            return None
        local = unquote(parts.path)
    elif scheme:
        sec.problem("path", f"unsupported scheme {scheme}://; use a local path, file:// or s3://")
        return None
    else:
        local = path
    resolved = Path(os.path.normpath(Path(local).expanduser().absolute()))
    if resolved == Path(resolved.anchor):
        sec.problem("path", "refusing to use the filesystem root as a dataset directory")
        return None
    return LocalLocation(resolved)


def _parse_s3_location(path: str, sec: _Section) -> S3Location | None:
    parts = urlsplit(path)
    prefix = parts.path.strip("/")
    if parts.query or parts.fragment:
        sec.problem("path", f"s3:// paths cannot have ?query or #fragment, got {path!r}")
    elif not _BUCKET.match(parts.netloc):
        sec.problem("path", f"invalid S3 bucket name {parts.netloc!r}")
    elif not prefix:
        sec.problem("path", "needs a prefix after the bucket (s3://bucket/prefix); a bucket root is refused")
    else:
        return S3Location(parts.netloc, prefix)
    return None


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


class _S3SettingsResolver:
    """Job values win; for an S3 target unset keys fall back to the AWS_* variables."""

    def __init__(self, sec: _Section | None, parent: _Section, *, use_env: bool) -> None:
        self._section = sec
        self._where = sec or parent
        self._key = "endpoint_url" if sec is not None else "s3"
        self._use_env = use_env

    def resolve(self) -> S3Config:
        endpoint = region = allow_http = None
        if self._section is not None:
            endpoint = self._section.string("endpoint_url")
            region = self._section.string("region")
            allow_http = self._section.boolean("allow_http")
            self._section.finish()
        from_env = endpoint is None
        if endpoint is None:
            endpoint = self._env("AWS_ENDPOINT_URL_S3") or self._env("AWS_ENDPOINT_URL")
        region = region or self._env("AWS_REGION") or self._env("AWS_DEFAULT_REGION")
        if allow_http is None:
            allow_http = self._allow_http_from_env()
        endpoint = self._validated_endpoint(endpoint, from_env=from_env, allow_http=bool(allow_http))
        return S3Config(endpoint_url=endpoint, region=region or "us-east-1", allow_http=bool(allow_http))

    def _env(self, name: str) -> str | None:
        return _env(name) if self._use_env else None

    def _allow_http_from_env(self) -> bool | None:
        raw = self._env("AWS_ALLOW_HTTP")
        if raw is None:
            return None
        if raw.lower() not in ("true", "false"):
            self._where.problem(self._key, f"AWS_ALLOW_HTTP must be true or false, got {raw!r}")
        return raw.lower() == "true"

    def _validated_endpoint(self, endpoint: str | None, *, from_env: bool, allow_http: bool) -> str | None:
        if endpoint is None:
            return None
        source = " (from AWS_ENDPOINT_URL_S3/AWS_ENDPOINT_URL)" if from_env else ""
        parts = urlsplit(endpoint)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/"):
            self._where.problem(self._key, f"expected http(s)://host[:port], got {endpoint!r}{source}")
        elif parts.scheme == "http" and not allow_http:
            self._where.problem(
                self._key,
                f"is plain http{source}; set target.s3.allow_http: true or AWS_ALLOW_HTTP=true to allow it",
            )
        return endpoint.rstrip("/")


def _parse_engine_options(
    sec: _Section | None, target: TargetConfig | None
) -> tuple[DuckDBOptions, tuple[str, ...]]:
    if sec is None:
        return DuckDBOptions(), ()
    others = tuple(key for key in sec.names() if key != ENGINE)
    for key in others:
        sec.ignore(key)  # other engines validate their own entries
    duck = sec.section(ENGINE)
    sec.finish()
    return (_parse_duckdb_options(duck, target) if duck else DuckDBOptions()), others


def _parse_duckdb_options(sec: _Section, target: TargetConfig | None) -> DuckDBOptions:
    size_hint = "expected a size such as '512MB' or '4GB'"
    memory_limit = sec.string("memory_limit", pattern=_SIZE, hint=size_hint)
    threads = sec.integer("threads", minimum=1)
    temp_directory = sec.string("temp_directory")
    preserve_order = sec.boolean("preserve_insertion_order")
    row_group_size = sec.integer("row_group_size", minimum=1)
    row_groups_per_file = sec.integer("row_groups_per_file", minimum=1)
    file_size_bytes = _size_or_int(sec, "file_size_bytes", size_hint)
    compression_level = sec.integer("compression_level", minimum=1, maximum=22)
    write_partition_columns = sec.boolean("write_partition_columns")
    tinyint1_as_boolean = sec.boolean("mysql_tinyint1_as_boolean")
    sec.finish()

    if compression_level is not None and target is not None and target.compression != "zstd":
        sec.problem("compression_level", "only valid with target.compression: zstd")
    return DuckDBOptions(
        memory_limit=memory_limit,
        threads=threads,
        temp_directory=temp_directory,
        preserve_insertion_order=True if preserve_order is None else preserve_order,
        row_group_size=row_group_size,
        row_groups_per_file=row_groups_per_file,
        file_size_bytes=file_size_bytes,
        compression_level=compression_level,
        write_partition_columns=bool(write_partition_columns),
        mysql_tinyint1_as_boolean=bool(tinyint1_as_boolean),
    )


def _size_or_int(sec: _Section, key: str, hint: str) -> int | str | None:
    value = sec.data.get(key)
    if isinstance(value, str):
        return sec.string(key, pattern=_SIZE, hint=hint)
    return sec.integer(key, minimum=1)
