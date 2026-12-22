"""Parse and validate a silver job (SILVER_JOB_SPEC.md) into immutable dataclasses.

Validation is strict and happens before any I/O: an unknown key, a wrong type or an
inconsistent option raises ``InvalidJobError`` (exit code 2). Checks that need the bronze
schema (does a column exist? is it a string?) happen later and are runtime errors.

This module is engine-neutral; ``parse_job(raw, engine, options_schema)`` validates the
engine's own ``engine_options`` entry with the schema the engine passes in and ignores
the entries of other engines.
"""

from __future__ import annotations

import datetime as _dt
import itertools
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

from .errors import InvalidJobError
from .silver_types import (
    DEFAULT_DATE,
    DEFAULT_FALSE,
    DEFAULT_TIMESTAMP,
    DEFAULT_TRUE,
    NUMERIC_KINDS,
    DatePattern,
    SilverType,
    compile_format,
    parse_type,
)

ENGINES = ("duckdb", "spark", "rust")
ACTIONS = ("fail", "quarantine", "drop", "warn")
CAST_ERROR_ACTIONS = ("fail", "quarantine", "drop", "null")
TARGET_MODES = ("overwrite", "overwrite_partitions", "append", "merge", "error_if_exists")
COMPRESSIONS = ("snappy", "zstd", "gzip", "none")
RULE_TYPES = ("not_null", "unique", "accepted_values", "range", "regex", "expression")
LINEAGE = ("_ingested_at", "_source")
PROCESSED_AT = "_silver_processed_at"
RECORD_HASH = "_record_hash"
REJECTION_REASON = "_rejection_reason"
AUDIT_COLUMNS = (*LINEAGE, PROCESSED_AT, RECORD_HASH)


@dataclass(frozen=True)
class S3Options:
    endpoint_url: str | None = None
    region: str | None = None
    allow_http: bool = False

    def resolved_region(self) -> str:
        return (
            self.region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
        )


@dataclass(frozen=True)
class Location:
    """A dataset location. ``path`` is absolute for local paths, ``bucket/key`` for S3."""

    uri: str
    scheme: str  # "file" or "s3"
    path: str

    def is_s3(self) -> bool:
        return self.scheme == "s3"

    def contains(self, other: Location) -> bool:
        if self.scheme != other.scheme:
            return False
        return other.path == self.path or other.path.startswith(self.path.rstrip("/") + "/")


@dataclass(frozen=True)
class Source:
    location: Location
    where: str | None
    s3: S3Options


@dataclass(frozen=True)
class CastSpec:
    column: str
    type: SilverType
    pattern: DatePattern | None = None  # date/timestamp grammar (format or default)
    format: str | None = None
    decimal_separator: str = "."
    thousands_separator: str | None = None
    true_values: tuple[str, ...] = DEFAULT_TRUE
    false_values: tuple[str, ...] = DEFAULT_FALSE


@dataclass(frozen=True)
class Transform:
    select: tuple[str, ...] | None = None
    exclude: tuple[str, ...] = ()
    rename: tuple[tuple[str, str], ...] = ()
    snake_case: bool = False
    trim: Any = False  # False | True | tuple of columns
    empty_to_null: Any = False
    null_values: tuple[str, ...] = ()
    lowercase: tuple[str, ...] = ()
    uppercase: tuple[str, ...] = ()
    cast: tuple[CastSpec, ...] = ()
    defaults: tuple[tuple[str, Any], ...] = ()
    filters: tuple[str, ...] = ()

    def cast_for(self, column: str) -> CastSpec | None:
        for spec in self.cast:
            if spec.column == column:
                return spec
        return None


@dataclass(frozen=True)
class Deduplicate:
    keys: tuple[str, ...]
    order_by: tuple[str, ...] = ("_ingested_at",)
    keep: str = "latest"


@dataclass(frozen=True)
class Rule:
    type: str
    name: str
    action: str
    columns: tuple[str, ...] = ()
    values: tuple[Any, ...] = ()
    min: Any = None
    max: Any = None
    inclusive: bool = True
    pattern: str | None = None
    expression: str | None = None

    @property
    def column(self) -> str:
        return self.columns[0]


@dataclass(frozen=True)
class Quarantine:
    location: Location
    mode: str = "append"


@dataclass(frozen=True)
class Results:
    location: Location
    run_id: str | None = None  # None: every process is its own run


@dataclass(frozen=True)
class Quality:
    on_cast_error: str = "fail"
    rules: tuple[Rule, ...] = ()
    max_rejected_rows: int | None = None
    max_rejected_ratio: float | None = None
    quarantine: Quarantine | None = None
    results: Results | None = None

    @property
    def row_rules(self) -> tuple[Rule, ...]:
        return tuple(rule for rule in self.rules if rule.type != "unique")

    @property
    def unique_rules(self) -> tuple[Rule, ...]:
        return tuple(rule for rule in self.rules if rule.type == "unique")


@dataclass(frozen=True)
class Audit:
    processed_at: bool = True
    keep_lineage: bool = True
    record_hash: bool = False
    record_hash_columns: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Target:
    location: Location
    mode: str = "overwrite"
    merge_keys: tuple[str, ...] | None = None
    partition_by: tuple[str, ...] = ()
    compression: str = "snappy"
    s3: S3Options = field(default_factory=S3Options)


@dataclass(frozen=True)
class Job:
    source: Source
    transform: Transform
    deduplicate: Deduplicate | None
    quality: Quality
    audit: Audit
    target: Target
    engine_options: Mapping[str, Any]
    raw: Mapping[str, Any]
    run_log: Location | None = None  # folder of the run records; uses target.s3


def load_raw(job_path: str | None, job_json: str | None) -> dict[str, Any]:
    """Read ``--job`` (YAML or JSON) or ``--job-json`` into a mapping."""
    if (job_path is None) == (job_json is None):
        raise InvalidJobError("give exactly one of --job or --job-json")
    raw = _load_json(job_json) if job_json is not None else _load_yaml_file(str(job_path))
    if not isinstance(raw, dict):
        raise InvalidJobError("the job must be a mapping at the top level")
    return raw


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidJobError(f"--job-json is not valid JSON: {exc}") from None


def _load_yaml_file(job_path: str) -> Any:
    try:
        with open(job_path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise InvalidJobError(f"cannot read job file {job_path}: {exc}") from None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise InvalidJobError(f"{job_path}: invalid YAML: {exc}") from None


def _mapping(value: Any, where: str, allowed: Sequence[str], required: Sequence[str] = ()) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise InvalidJobError(f"{where} must be a mapping")
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        raise InvalidJobError(f"{where}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(allowed)}")
    missing = [key for key in required if value.get(key) is None]
    if missing:
        raise InvalidJobError(f"{_join(where, missing[0])} is required")
    return value


def _join(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _str(value: Any, where: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise InvalidJobError(f"{where} must be a string")
    if not allow_empty and not value.strip():
        raise InvalidJobError(f"{where} must not be empty")
    return value


def _opt_str(value: Any, where: str) -> str | None:
    return None if value is None else _str(value, where)


def _bool(value: Any, where: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise InvalidJobError(f"{where} must be true or false")
    return value


def _enum(value: Any, where: str, choices: Sequence[str], default: str) -> str:
    if value is None:
        return default
    if value not in choices:
        raise InvalidJobError(f"{where} must be one of {', '.join(choices)}; got {value!r}")
    return value


def _names(value: Any, where: str, non_empty: bool = False, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if value is None:
        if non_empty:
            raise InvalidJobError(f"{where} is required and must be a non-empty list")
        return default
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise InvalidJobError(f"{where} must be a list of column names")
    if non_empty and not value:
        raise InvalidJobError(f"{where} must not be empty")
    if len(set(value)) != len(value):
        raise InvalidJobError(f"{where} lists a column twice")
    return tuple(value)


def _bool_or_names(value: Any, where: str) -> Any:
    if value is None or value is False:
        return False
    if value is True:
        return True
    return _names(value, where)


def _scalar(value: Any, where: str) -> Any:
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, (str, bool, int, float)):
        return value
    raise InvalidJobError(f"{where} must be a string, number or boolean")


def _optional_scalar(value: Any, where: str) -> Any:
    return None if value is None else _scalar(value, where)


def _int(value: Any, where: str, minimum: int = 0) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InvalidJobError(f"{where} must be an integer >= {minimum}")
    return value


def _string_list(value: Any, where: str, message: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidJobError(f"{where} {message}")
    return tuple(value)


def _dict_or_empty(value: Any, where: str, message: str) -> dict[Any, Any]:
    value = value or {}
    if not isinstance(value, dict):
        raise InvalidJobError(f"{where} {message}")
    return value


def _location(value: Any, where: str) -> Location:
    text = _str(value, where).strip()
    if text.startswith("s3://"):
        rest = text[len("s3://") :].strip("/")
        bucket, _, _key = rest.partition("/")
        if not bucket:
            raise InvalidJobError(f"{where}: {text!r} has no bucket")
        return Location(uri=f"s3://{rest}", scheme="s3", path=rest)
    if "://" in text and not text.startswith("file://"):
        raise InvalidJobError(f"{where}: unsupported scheme in {text!r}; use a local path, file:// or s3://")
    local = text[len("file://") :] if text.startswith("file://") else text
    local = os.path.abspath(local)
    return Location(uri=local, scheme="file", path=local.rstrip("/") or "/")


def _is_s3_path(path: Any) -> bool:
    return isinstance(path, str) and path.strip().startswith("s3://")


class S3OptionsResolver:
    """Job values win; for S3 locations unset keys fall back to the AWS_* environment variables."""

    def __init__(self, value: Any, where: str, use_env: bool = True):
        self.where = where
        self.use_env = use_env
        self.data = _mapping(value, where, ("endpoint_url", "region", "allow_http"))

    def resolve(self) -> S3Options:
        endpoint, origin = self._endpoint()
        region = self._region()
        allow_http = self._allow_http()
        if endpoint is not None:
            self._check_endpoint(endpoint, origin, allow_http)
        return S3Options(endpoint, region, allow_http)

    def _env(self, name: str) -> str | None:
        if not self.use_env:
            return None
        return os.environ.get(name, "").strip() or None

    def _endpoint(self) -> tuple[str | None, str]:
        endpoint = _opt_str(self.data.get("endpoint_url"), _join(self.where, "endpoint_url"))
        if endpoint is not None:
            return endpoint, ""
        endpoint = self._env("AWS_ENDPOINT_URL_S3") or self._env("AWS_ENDPOINT_URL")
        return endpoint, " (from AWS_ENDPOINT_URL_S3/AWS_ENDPOINT_URL)" if endpoint else ""

    def _region(self) -> str | None:
        configured = _opt_str(self.data.get("region"), _join(self.where, "region"))
        return configured or self._env("AWS_REGION") or self._env("AWS_DEFAULT_REGION")

    def _allow_http(self) -> bool:
        if self.data.get("allow_http") is not None:
            return _bool(self.data.get("allow_http"), _join(self.where, "allow_http"), False)
        raw = self._env("AWS_ALLOW_HTTP")
        if raw is None:
            return False
        if raw.lower() not in ("true", "false"):
            raise InvalidJobError(f"AWS_ALLOW_HTTP must be true or false, got {raw!r}")
        return raw.lower() == "true"

    def _check_endpoint(self, endpoint: str, origin: str, allow_http: bool) -> None:
        key = _join(self.where, "endpoint_url")
        if not endpoint.startswith(("http://", "https://")):
            raise InvalidJobError(f"{key}{origin} must start with http:// or https://")
        if endpoint.startswith("http://") and not allow_http:
            raise InvalidJobError(
                f"{key}{origin} is plain http; "
                f"set {_join(self.where, 'allow_http')}: true or AWS_ALLOW_HTTP=true"
            )


def _s3(value: Any, where: str, use_env: bool = True) -> S3Options:
    return S3OptionsResolver(value, where, use_env).resolve()


OptionsValidator = Callable[[dict[str, Any], str], dict[str, Any]]


def parse_job(raw: Mapping[str, Any], engine: str, validate_options: OptionsValidator | None = None) -> Job:
    top = _mapping(
        raw,
        "",
        (
            "version",
            "source",
            "transform",
            "deduplicate",
            "quality",
            "audit",
            "target",
            "run_log",
            "engine_options",
        ),
        ("version", "source", "target"),
    )
    if top["version"] != 1 or isinstance(top["version"], bool):
        raise InvalidJobError(f"version must be 1, got {top['version']!r}")

    source = _parse_source(top["source"])
    transform = TransformParser(top.get("transform")).parse()
    dedup = _parse_dedup(top.get("deduplicate"))
    quality = _parse_quality(top.get("quality"))
    audit = _parse_audit(top.get("audit"))
    target = _parse_target(top["target"], dedup)
    options = _parse_engine_options(top.get("engine_options"), engine, validate_options)
    run_log = _parse_run_log(top.get("run_log"), target)
    _check_distinct_locations(source, quality, target, run_log)
    return Job(source, transform, dedup, quality, audit, target, options, dict(raw), run_log)


def _parse_source(value: Any) -> Source:
    data = _mapping(value, "source", ("path", "where", "s3"), ("path",))
    return Source(
        location=_location(data["path"], "source.path"),
        where=_opt_str(data.get("where"), "source.where"),
        s3=_s3(data.get("s3"), "source.s3", _is_s3_path(data["path"])),
    )


_TRANSFORM_KEYS = (
    "select",
    "exclude",
    "rename",
    "snake_case",
    "trim",
    "empty_to_null",
    "null_values",
    "lowercase",
    "uppercase",
    "cast",
    "defaults",
    "filters",
)
_HIDDEN_PREFIX = "__s_"


class TransformParser:
    def __init__(self, value: Any):
        self.data = _mapping(value, "transform", _TRANSFORM_KEYS)

    def parse(self) -> Transform:
        select, exclude = self._selection()
        rename = self._rename(select, exclude)
        null_values = _string_list(
            self.data.get("null_values"),
            "transform.null_values",
            "must be a list of strings (quote YAML yes/no/on/off/null)",
        )
        lowercase, uppercase = self._case_columns()
        casts = self._casts()
        defaults = self._defaults()
        filters = self._filters()
        return Transform(
            select=select,
            exclude=exclude,
            rename=rename,
            snake_case=_bool(self.data.get("snake_case"), "transform.snake_case", False),
            trim=_bool_or_names(self.data.get("trim"), "transform.trim"),
            empty_to_null=_bool_or_names(self.data.get("empty_to_null"), "transform.empty_to_null"),
            null_values=null_values,
            lowercase=lowercase,
            uppercase=uppercase,
            cast=casts,
            defaults=defaults,
            filters=filters,
        )

    def _selection(self) -> tuple[tuple[str, ...] | None, tuple[str, ...]]:
        raw_select = self.data.get("select")
        select = None if raw_select is None else _names(raw_select, "transform.select", non_empty=True)
        exclude = _names(self.data.get("exclude"), "transform.exclude")
        if select is not None and exclude:
            raise InvalidJobError("transform.select and transform.exclude cannot be used together")
        return select, exclude

    def _rename(
        self, select: tuple[str, ...] | None, exclude: tuple[str, ...]
    ) -> tuple[tuple[str, str], ...]:
        raw = _dict_or_empty(
            self.data.get("rename"), "transform.rename", "must be a mapping of bronze name -> silver name"
        )
        for key, new in raw.items():
            _str(key, "transform.rename key")
            _str(new, f"transform.rename.{key}")
        if len(set(raw.values())) != len(raw):
            raise InvalidJobError("transform.rename maps two columns to the same name")
        self._refuse_audit_names(("select", select or ()), ("exclude", exclude), ("rename", raw))
        reserved = [new for new in raw.values() if new in AUDIT_COLUMNS or new.startswith(_HIDDEN_PREFIX)]
        if reserved:
            raise InvalidJobError(f"transform.rename: {reserved[0]!r} is a reserved column name")
        return tuple(raw.items())

    @staticmethod
    def _refuse_audit_names(*entries: tuple[str, Any]) -> None:
        for key, names in entries:
            audit = [name for name in names if name in AUDIT_COLUMNS]
            if audit:
                raise InvalidJobError(
                    f"transform.{key} names {audit[0]}; lineage and audit columns are controlled "
                    "by the audit block"
                )

    def _case_columns(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        lowercase = _names(self.data.get("lowercase"), "transform.lowercase")
        uppercase = _names(self.data.get("uppercase"), "transform.uppercase")
        both = sorted(set(lowercase) & set(uppercase))
        if both:
            raise InvalidJobError(f"transform.lowercase and transform.uppercase both list {', '.join(both)}")
        return lowercase, uppercase

    def _casts(self) -> tuple[CastSpec, ...]:
        raw = _dict_or_empty(self.data.get("cast"), "transform.cast", "must be a mapping of column -> type")
        return tuple(_parse_cast(column, spec) for column, spec in raw.items())

    def _defaults(self) -> tuple[tuple[str, Any], ...]:
        raw = _dict_or_empty(
            self.data.get("defaults"), "transform.defaults", "must be a mapping of column -> value"
        )
        return tuple(self._default(column, value) for column, value in raw.items())

    @staticmethod
    def _default(column: Any, value: Any) -> tuple[str, Any]:
        _str(column, "transform.defaults key")
        if value is None:
            raise InvalidJobError(f"transform.defaults.{column} must not be null")
        return column, _scalar(value, f"transform.defaults.{column}")

    def _filters(self) -> tuple[str, ...]:
        raw = self.data.get("filters")
        if raw is None:
            return ()
        if not isinstance(raw, list):
            raise InvalidJobError("transform.filters must be a list of SQL expressions")
        return tuple(_str(item, f"transform.filters[{i}]") for i, item in enumerate(raw))


_CAST_KEYS = ("type", "format", "decimal_separator", "thousands_separator", "true_values", "false_values")
_OPTION_KINDS = {
    "format": ("date", "timestamp"),
    "decimal_separator": NUMERIC_KINDS,
    "thousands_separator": NUMERIC_KINDS,
    "true_values": ("boolean",),
    "false_values": ("boolean",),
}


class CastSpecParser:
    def __init__(self, column: Any, spec: Any):
        self.where = f"transform.cast.{column}"
        self.column = _str(column, "transform.cast key")
        self.data = _mapping(
            {"type": spec} if isinstance(spec, str) else spec, self.where, _CAST_KEYS, ("type",)
        )
        self.type = parse_type(self.data["type"], f"{self.where}.type")

    def parse(self) -> CastSpec:
        self._refuse_options_of_other_kinds()
        fmt = _opt_str(self.data.get("format"), f"{self.where}.format")
        pattern = self._date_pattern(fmt)
        decimal_sep, thousands_sep = self._separators()
        true_values, false_values = self._boolean_tokens()
        return CastSpec(
            self.column,
            self.type,
            pattern,
            fmt,
            decimal_sep,
            thousands_sep,
            true_values,
            false_values,
        )

    def _refuse_options_of_other_kinds(self) -> None:
        for key, kinds in _OPTION_KINDS.items():
            if self.data.get(key) is not None and self.type.kind not in kinds:
                raise InvalidJobError(
                    f"{self.where}.{key} is only valid for {', '.join(kinds)} (type is {self.type})"
                )

    def _date_pattern(self, fmt: str | None) -> DatePattern | None:
        kind = self.type.kind
        if kind not in ("date", "timestamp"):
            return None
        if fmt is not None:
            return compile_format(fmt, kind, f"{self.where}.format")
        return DEFAULT_DATE if kind == "date" else DEFAULT_TIMESTAMP

    def _separators(self) -> tuple[str, str | None]:
        decimal_sep = self._separator("decimal_separator") or "."
        thousands_sep = self._separator("thousands_separator")
        if thousands_sep == decimal_sep and self.type.kind in ("double", "decimal"):
            raise InvalidJobError(f"{self.where}: thousands_separator and decimal_separator must differ")
        return decimal_sep, thousands_sep

    def _separator(self, key: str) -> str | None:
        value = self.data.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or len(value) != 1 or value.isdigit() or value in "+-":
            raise InvalidJobError(f"{self.where}.{key} must be one non-digit character")
        return value

    def _boolean_tokens(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        true_values = self._tokens("true_values", DEFAULT_TRUE)
        false_values = self._tokens("false_values", DEFAULT_FALSE)
        overlap = sorted(set(true_values) & set(false_values))
        if overlap:
            raise InvalidJobError(f"{self.where}: {', '.join(overlap)} is both a true and a false value")
        return true_values, false_values

    def _tokens(self, key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        value = self.data.get(key)
        if value is None:
            return default
        valid = isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value)
        if not valid:
            raise InvalidJobError(
                f"{self.where}.{key} must be a non-empty list of strings (quote YAML yes/no/on/off)"
            )
        return tuple(v.strip().lower() for v in value)


def _parse_cast(column: Any, spec: Any) -> CastSpec:
    return CastSpecParser(column, spec).parse()


def _parse_dedup(value: Any) -> Deduplicate | None:
    if value is None:
        return None
    data = _mapping(value, "deduplicate", ("keys", "order_by", "keep"), ("keys",))
    return Deduplicate(
        keys=_names(data["keys"], "deduplicate.keys", non_empty=True),
        order_by=_names(data.get("order_by"), "deduplicate.order_by", default=("_ingested_at",))
        or ("_ingested_at",),
        keep=_enum(data.get("keep"), "deduplicate.keep", ("latest", "earliest"), "latest"),
    )


_RULE_KEYS = {
    "not_null": ("columns",),
    "unique": ("columns",),
    "accepted_values": ("column", "values"),
    "range": ("column", "min", "max", "inclusive"),
    "regex": ("column", "pattern"),
    "expression": ("expression",),
}


def _parse_quality(value: Any) -> Quality:
    data = _mapping(
        value,
        "quality",
        ("on_cast_error", "rules", "max_rejected_rows", "max_rejected_ratio", "quarantine", "results"),
    )
    on_cast_error = _enum(data.get("on_cast_error"), "quality.on_cast_error", CAST_ERROR_ACTIONS, "fail")
    rules = _parse_rules(data.get("rules"))
    ratio = _parse_ratio(data.get("max_rejected_ratio"))
    quarantine = _parse_quarantine(data.get("quarantine"))
    uses_quarantine = on_cast_error == "quarantine" or any(rule.action == "quarantine" for rule in rules)
    if uses_quarantine and quarantine is None:
        raise InvalidJobError("quality.quarantine.path is required when an action is quarantine")
    return Quality(
        on_cast_error=on_cast_error,
        rules=rules,
        max_rejected_rows=_int(data.get("max_rejected_rows"), "quality.max_rejected_rows"),
        max_rejected_ratio=ratio,
        quarantine=quarantine,
        results=_parse_results(data.get("results")),
    )


def _parse_rules(value: Any) -> tuple[Rule, ...]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise InvalidJobError("quality.rules must be a list")
    rules = [rule for i, item in enumerate(value) for rule in RuleParser(item, f"quality.rules[{i}]").parse()]
    names = [rule.name for rule in rules]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise InvalidJobError(f"quality.rules: duplicate rule name(s) {', '.join(duplicated)}")
    return tuple(rules)


def _parse_ratio(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise InvalidJobError("quality.max_rejected_ratio must be a number between 0 and 1")
    return float(value)


def _parse_quarantine(value: Any) -> Quarantine | None:
    if value is None:
        return None
    data = _mapping(value, "quality.quarantine", ("path", "mode"), ("path",))
    return Quarantine(
        _location(data["path"], "quality.quarantine.path"),
        _enum(data.get("mode"), "quality.quarantine.mode", ("append", "overwrite"), "append"),
    )


def _parse_results(value: Any) -> Results | None:
    if value is None:
        return None
    data = _mapping(value, "quality.results", ("path", "run_id"), ("path",))
    return Results(
        _location(data["path"], "quality.results.path"),
        _opt_str(data.get("run_id"), "quality.results.run_id"),
    )


class RuleParser:
    """One ``quality.rules`` entry; ``not_null`` over several columns yields one rule per column."""

    def __init__(self, value: Any, where: str):
        if not isinstance(value, dict) or "type" not in value:
            raise InvalidJobError(f"{where} must be a mapping with a 'type'")
        self.type = value["type"]
        if self.type not in _RULE_KEYS:
            raise InvalidJobError(f"{where}.type must be one of {', '.join(RULE_TYPES)}; got {self.type!r}")
        self.where = where
        self.data = _mapping(value, where, ("type", "name", "action", *_RULE_KEYS[self.type]))
        self.action = _enum(self.data.get("action"), f"{where}.action", ACTIONS, "fail")
        self.name = _opt_str(self.data.get("name"), f"{where}.name")

    def parse(self) -> list[Rule]:
        parsers: dict[str, Callable[[], list[Rule]]] = {
            "not_null": self._column_list_rules,
            "unique": self._column_list_rules,
            "expression": self._expression_rule,
            "accepted_values": self._accepted_values_rule,
            "range": self._range_rule,
            "regex": self._regex_rule,
        }
        return parsers[self.type]()

    def _column_list_rules(self) -> list[Rule]:
        columns = _names(self.data.get("columns"), f"{self.where}.columns", non_empty=True)
        if self.type == "not_null" and self.name is None:
            return [Rule("not_null", f"not_null:{column}", self.action, (column,)) for column in columns]
        return [Rule(self.type, self.name or f"{self.type}:{','.join(columns)}", self.action, columns)]

    def _expression_rule(self) -> list[Rule]:
        if self.name is None:
            raise InvalidJobError(f"{self.where}.name is required for expression rules")
        if self.data.get("expression") is None:
            raise InvalidJobError(f"{self.where}.expression is required")
        expression = _str(self.data["expression"], f"{self.where}.expression")
        return [Rule("expression", self.name, self.action, expression=expression)]

    def _single_column(self) -> tuple[str, ...]:
        column = self.data.get("column")
        if column is None:
            raise InvalidJobError(f"{self.where}.column is required")
        return (_str(column, f"{self.where}.column"),)

    def _single_column_rule(self, **fields: Any) -> list[Rule]:
        columns = self._single_column()
        name = self.name or f"{self.type}:{columns[0]}"
        return [Rule(self.type, name, self.action, columns, **fields)]

    def _accepted_values_rule(self) -> list[Rule]:
        columns = self._single_column()
        values = self.data.get("values")
        if not isinstance(values, list) or not values:
            raise InvalidJobError(f"{self.where}.values must be a non-empty list")
        scalars = tuple(_scalar(v, f"{self.where}.values[{i}]") for i, v in enumerate(values))
        name = self.name or f"{self.type}:{columns[0]}"
        return [Rule(self.type, name, self.action, columns, values=scalars)]

    def _range_rule(self) -> list[Rule]:
        columns = self._single_column()
        low = _optional_scalar(self.data.get("min"), f"{self.where}.min")
        high = _optional_scalar(self.data.get("max"), f"{self.where}.max")
        if low is None and high is None:
            raise InvalidJobError(f"{self.where} needs min, max or both")
        inclusive = _bool(self.data.get("inclusive"), f"{self.where}.inclusive", True)
        name = self.name or f"{self.type}:{columns[0]}"
        return [Rule(self.type, name, self.action, columns, min=low, max=high, inclusive=inclusive)]

    def _regex_rule(self) -> list[Rule]:
        columns = self._single_column()
        pattern = self.data.get("pattern")
        if pattern is None:
            raise InvalidJobError(f"{self.where}.pattern is required")
        name = self.name or f"regex:{columns[0]}"
        return [Rule("regex", name, self.action, columns, pattern=_str(pattern, f"{self.where}.pattern"))]


def _parse_audit(value: Any) -> Audit:
    data = _mapping(value, "audit", ("processed_at", "keep_lineage", "record_hash", "record_hash_columns"))
    record_hash = _bool(data.get("record_hash"), "audit.record_hash", False)
    return Audit(
        processed_at=_bool(data.get("processed_at"), "audit.processed_at", True),
        keep_lineage=_bool(data.get("keep_lineage"), "audit.keep_lineage", True),
        record_hash=record_hash,
        record_hash_columns=_parse_record_hash_columns(data.get("record_hash_columns"), record_hash),
    )


def _parse_record_hash_columns(value: Any, record_hash: bool) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not record_hash:
        raise InvalidJobError("audit.record_hash_columns needs audit.record_hash: true")
    columns = _names(value, "audit.record_hash_columns", non_empty=True)
    audit = [c for c in columns if c in AUDIT_COLUMNS]
    if audit:
        raise InvalidJobError(f"audit.record_hash_columns cannot include {', '.join(audit)}")
    return columns


def _parse_target(value: Any, dedup: Deduplicate | None) -> Target:
    data = _mapping(
        value, "target", ("path", "mode", "merge_keys", "partition_by", "compression", "s3"), ("path",)
    )
    mode = _enum(data.get("mode"), "target.mode", TARGET_MODES, "overwrite")
    partition_by = _names(data.get("partition_by"), "target.partition_by")
    if mode == "overwrite_partitions" and not partition_by:
        raise InvalidJobError("target.mode overwrite_partitions needs target.partition_by")
    audit = [c for c in partition_by if c in AUDIT_COLUMNS]
    if audit:
        raise InvalidJobError(f"target.partition_by cannot use {', '.join(audit)}")
    return Target(
        location=_location(data["path"], "target.path"),
        mode=mode,
        merge_keys=_parse_merge_keys(data.get("merge_keys"), mode, dedup),
        partition_by=partition_by,
        compression=_enum(data.get("compression"), "target.compression", COMPRESSIONS, "snappy"),
        s3=_s3(data.get("s3"), "target.s3", _is_s3_path(data["path"])),
    )


def _parse_merge_keys(value: Any, mode: str, dedup: Deduplicate | None) -> tuple[str, ...] | None:
    if value is not None:
        if mode != "merge":
            raise InvalidJobError("target.merge_keys is only valid with target.mode: merge")
        return _names(value, "target.merge_keys", non_empty=True)
    if mode != "merge":
        return None
    if dedup is None:
        raise InvalidJobError("target.mode merge needs target.merge_keys or deduplicate.keys")
    return dedup.keys


def _parse_run_log(value: Any, target: Target) -> Location | None:
    if value is None:
        return None
    data = _mapping(value, "run_log", ("path",), ("path",))
    location = _location(data["path"], "run_log.path")
    if location.scheme != target.location.scheme:
        raise InvalidJobError(
            "run_log.path must be on the same storage as target.path (both s3:// or both local)"
        )
    return location


def _parse_engine_options(value: Any, engine: str, validate: OptionsValidator | None) -> dict[str, Any]:
    data = _mapping(value, "engine_options", ENGINES)
    own = data.get(engine)
    if own is None:
        own = {}
    if not isinstance(own, dict):
        raise InvalidJobError(f"engine_options.{engine} must be a mapping")
    return validate(own, f"engine_options.{engine}") if validate else dict(own)


def _check_distinct_locations(
    source: Source, quality: Quality, target: Target, run_log: Location | None
) -> None:
    locations = [("source.path", source.location), ("target.path", target.location)]
    if quality.quarantine is not None:
        locations.append(("quality.quarantine.path", quality.quarantine.location))
    if quality.results is not None:
        locations.append(("quality.results.path", quality.results.location))
    if run_log is not None:
        locations.append(("run_log.path", run_log))
    for (name_a, loc_a), (name_b, loc_b) in itertools.combinations(locations, 2):
        if loc_a.contains(loc_b) or loc_b.contains(loc_a):
            raise InvalidJobError(
                f"{name_a} and {name_b} must be different locations, neither inside the other"
            )


class EngineOptionsValidator:
    """Strict validator of one engine's options; ``schema`` maps key -> (kind, default), where
    kind is ``int``, ``str``, ``bool`` or ``map`` (string -> string)."""

    def __init__(self, schema: Mapping[str, tuple[str, Any]]):
        self.schema = schema

    def __call__(self, value: dict[str, Any], where: str) -> dict[str, Any]:
        data = _mapping(value, where, tuple(self.schema))
        return {
            key: default
            if data.get(key) is None
            else self._validate(kind, data[key], f"{where}.{key}", default)
            for key, (kind, default) in self.schema.items()
        }

    @staticmethod
    def _validate(kind: str, item: Any, where: str, default: Any) -> Any:
        if kind == "int":
            return _int(item, where, minimum=1)
        if kind == "str":
            return _str(item, where)
        if kind == "bool":
            return _bool(item, where, bool(default))
        if kind != "map":  # pragma: no cover - programming error
            raise ValueError(kind)
        if not isinstance(item, dict) or not all(isinstance(k, str) for k in item):
            raise InvalidJobError(f"{where} must be a mapping of string keys")
        return {k: v if isinstance(v, str) else json.dumps(v) for k, v in item.items()}


def options_validator(schema: Mapping[str, tuple[str, Any]]) -> OptionsValidator:
    return EngineOptionsValidator(schema)
