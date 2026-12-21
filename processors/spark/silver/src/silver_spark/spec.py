"""Parse and validate a silver job (SILVER_JOB_SPEC.md) into immutable dataclasses.

Validation is strict and happens before any I/O: an unknown key, a wrong type or an
inconsistent option raises ``InvalidJob`` (exit code 2). Checks that need the bronze
schema (does a column exist? is it a string?) happen later and are runtime errors.

This module is engine-neutral; ``parse_job(raw, engine, options_schema)`` validates the
engine's own ``engine_options`` entry with the schema the engine passes in and ignores
the entries of other engines.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

from .errors import InvalidJob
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

# ------------------------------------------------------------------------ dataclasses


@dataclass(frozen=True)
class S3Options:
    endpoint_url: str | None = None
    region: str | None = None
    allow_http: bool = False

    def resolved_region(self) -> str:
        return self.region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"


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
class Quality:
    on_cast_error: str = "fail"
    rules: tuple[Rule, ...] = ()
    max_rejected_rows: int | None = None
    max_rejected_ratio: float | None = None
    quarantine: Quarantine | None = None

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


# ---------------------------------------------------------------------------- loading


def load_raw(job_path: str | None, job_json: str | None) -> dict[str, Any]:
    """Read ``--job`` (YAML or JSON) or ``--job-json`` into a mapping."""
    if (job_path is None) == (job_json is None):
        raise InvalidJob("give exactly one of --job or --job-json")
    if job_json is not None:
        try:
            raw = json.loads(job_json)
        except json.JSONDecodeError as exc:
            raise InvalidJob(f"--job-json is not valid JSON: {exc}") from None
    else:
        try:
            with open(str(job_path), encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            raise InvalidJob(f"cannot read job file {job_path}: {exc}") from None
        try:
            raw = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise InvalidJob(f"{job_path}: invalid YAML: {exc}") from None
    if not isinstance(raw, dict):
        raise InvalidJob("the job must be a mapping at the top level")
    return raw


# ------------------------------------------------------------------------- primitives

_MISSING = object()


def _mapping(value: Any, where: str, allowed: Sequence[str], required: Sequence[str] = ()) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise InvalidJob(f"{where} must be a mapping")
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        raise InvalidJob(f"{where}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(allowed)}")
    for key in required:
        if value.get(key) is None:
            raise InvalidJob(f"{_join(where, key)} is required")
    return value


def _join(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _str(value: Any, where: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise InvalidJob(f"{where} must be a string")
    if not allow_empty and not value.strip():
        raise InvalidJob(f"{where} must not be empty")
    return value


def _opt_str(value: Any, where: str) -> str | None:
    return None if value is None else _str(value, where)


def _bool(value: Any, where: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise InvalidJob(f"{where} must be true or false")
    return value


def _enum(value: Any, where: str, choices: Sequence[str], default: str) -> str:
    if value is None:
        return default
    if value not in choices:
        raise InvalidJob(f"{where} must be one of {', '.join(choices)}; got {value!r}")
    return value


def _names(value: Any, where: str, non_empty: bool = False, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if value is None:
        if non_empty:
            raise InvalidJob(f"{where} is required and must be a non-empty list")
        return default
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise InvalidJob(f"{where} must be a list of column names")
    if non_empty and not value:
        raise InvalidJob(f"{where} must not be empty")
    if len(set(value)) != len(value):
        raise InvalidJob(f"{where} lists a column twice")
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
    raise InvalidJob(f"{where} must be a string, number or boolean")


def _int(value: Any, where: str, minimum: int = 0) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InvalidJob(f"{where} must be an integer >= {minimum}")
    return value


def _location(value: Any, where: str) -> Location:
    text = _str(value, where).strip()
    if text.startswith("s3://"):
        rest = text[len("s3://") :].strip("/")
        bucket, _, _key = rest.partition("/")
        if not bucket:
            raise InvalidJob(f"{where}: {text!r} has no bucket")
        return Location(uri=f"s3://{rest}", scheme="s3", path=rest)
    if "://" in text and not text.startswith("file://"):
        raise InvalidJob(f"{where}: unsupported scheme in {text!r}; use a local path, file:// or s3://")
    local = text[len("file://") :] if text.startswith("file://") else text
    local = os.path.abspath(local)
    return Location(uri=local, scheme="file", path=local.rstrip("/") or "/")


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def _no_env(name: str) -> str | None:
    return None


def _is_s3_path(path: Any) -> bool:
    return isinstance(path, str) and path.strip().startswith("s3://")


def _s3(value: Any, where: str, use_env: bool = True) -> S3Options:
    """Job values win; for S3 locations unset keys fall back to the AWS_* environment variables."""
    env = _env if use_env else _no_env
    data = _mapping(value, where, ("endpoint_url", "region", "allow_http"))
    endpoint = _opt_str(data.get("endpoint_url"), _join(where, "endpoint_url"))
    source = ""
    if endpoint is None:
        endpoint = env("AWS_ENDPOINT_URL_S3") or env("AWS_ENDPOINT_URL")
        source = " (from AWS_ENDPOINT_URL_S3/AWS_ENDPOINT_URL)" if endpoint else ""
    region = _opt_str(data.get("region"), _join(where, "region")) or env("AWS_REGION") or env("AWS_DEFAULT_REGION")
    if data.get("allow_http") is not None:
        allow_http = _bool(data.get("allow_http"), _join(where, "allow_http"), False)
    else:
        raw = env("AWS_ALLOW_HTTP")
        if raw is not None and raw.lower() not in ("true", "false"):
            raise InvalidJob(f"AWS_ALLOW_HTTP must be true or false, got {raw!r}")
        allow_http = raw is not None and raw.lower() == "true"
    if endpoint is not None:
        if not endpoint.startswith(("http://", "https://")):
            raise InvalidJob(f"{_join(where, 'endpoint_url')}{source} must start with http:// or https://")
        if endpoint.startswith("http://") and not allow_http:
            raise InvalidJob(
                f"{_join(where, 'endpoint_url')}{source} is plain http; "
                f"set {_join(where, 'allow_http')}: true or AWS_ALLOW_HTTP=true"
            )
    return S3Options(endpoint, region, allow_http)


# ------------------------------------------------------------------------------ parse

OptionsValidator = Callable[[dict[str, Any], str], dict[str, Any]]


def parse_job(raw: Mapping[str, Any], engine: str, validate_options: OptionsValidator | None = None) -> Job:
    top = _mapping(
        raw,
        "",
        ("version", "source", "transform", "deduplicate", "quality", "audit", "target", "engine_options"),
        ("version", "source", "target"),
    )
    if top["version"] != 1 or isinstance(top["version"], bool):
        raise InvalidJob(f"version must be 1, got {top['version']!r}")

    source = _parse_source(top["source"])
    transform = _parse_transform(top.get("transform"))
    dedup = _parse_dedup(top.get("deduplicate"))
    quality = _parse_quality(top.get("quality"))
    audit = _parse_audit(top.get("audit"))
    target = _parse_target(top["target"], dedup)
    options = _parse_engine_options(top.get("engine_options"), engine, validate_options)
    _cross_checks(source, transform, quality, audit, target)
    return Job(source, transform, dedup, quality, audit, target, options, dict(raw))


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


def _parse_transform(value: Any) -> Transform:
    data = _mapping(value, "transform", _TRANSFORM_KEYS)
    select = None if data.get("select") is None else _names(data["select"], "transform.select", non_empty=True)
    exclude = _names(data.get("exclude"), "transform.exclude")
    if select is not None and exclude:
        raise InvalidJob("transform.select and transform.exclude cannot be used together")

    rename_raw = data.get("rename") or {}
    if not isinstance(rename_raw, dict):
        raise InvalidJob("transform.rename must be a mapping of bronze name -> silver name")
    rename = []
    for key, new in rename_raw.items():
        _str(key, "transform.rename key")
        _str(new, f"transform.rename.{key}")
        rename.append((key, new))
    if len({new for _, new in rename}) != len(rename):
        raise InvalidJob("transform.rename maps two columns to the same name")

    for where, names in (("select", select or ()), ("exclude", exclude), ("rename", [k for k, _ in rename])):
        for name in names:
            if name in AUDIT_COLUMNS:
                raise InvalidJob(
                    f"transform.{where} names {name}; lineage and audit columns are controlled by the audit block"
                )
    for _, new in rename:
        if new in AUDIT_COLUMNS or new.startswith("__s_"):
            raise InvalidJob(f"transform.rename: {new!r} is a reserved column name")

    null_values_raw = data.get("null_values")
    if null_values_raw is None:
        null_values: tuple[str, ...] = ()
    elif isinstance(null_values_raw, list) and all(isinstance(v, str) for v in null_values_raw):
        null_values = tuple(null_values_raw)
    else:
        raise InvalidJob("transform.null_values must be a list of strings (quote YAML yes/no/on/off/null)")

    lowercase = _names(data.get("lowercase"), "transform.lowercase")
    uppercase = _names(data.get("uppercase"), "transform.uppercase")
    both = sorted(set(lowercase) & set(uppercase))
    if both:
        raise InvalidJob(f"transform.lowercase and transform.uppercase both list {', '.join(both)}")

    casts_raw = data.get("cast") or {}
    if not isinstance(casts_raw, dict):
        raise InvalidJob("transform.cast must be a mapping of column -> type")
    casts = tuple(_parse_cast(column, spec) for column, spec in casts_raw.items())

    defaults_raw = data.get("defaults") or {}
    if not isinstance(defaults_raw, dict):
        raise InvalidJob("transform.defaults must be a mapping of column -> value")
    defaults = []
    for column, default in defaults_raw.items():
        _str(column, "transform.defaults key")
        if default is None:
            raise InvalidJob(f"transform.defaults.{column} must not be null")
        defaults.append((column, _scalar(default, f"transform.defaults.{column}")))

    filters_raw = data.get("filters")
    if filters_raw is None:
        filters: tuple[str, ...] = ()
    elif isinstance(filters_raw, list):
        filters = tuple(_str(item, f"transform.filters[{i}]") for i, item in enumerate(filters_raw))
    else:
        raise InvalidJob("transform.filters must be a list of SQL expressions")

    return Transform(
        select=select,
        exclude=exclude,
        rename=tuple(rename),
        snake_case=_bool(data.get("snake_case"), "transform.snake_case", False),
        trim=_bool_or_names(data.get("trim"), "transform.trim"),
        empty_to_null=_bool_or_names(data.get("empty_to_null"), "transform.empty_to_null"),
        null_values=null_values,
        lowercase=lowercase,
        uppercase=uppercase,
        cast=casts,
        defaults=tuple(defaults),
        filters=filters,
    )


_CAST_KEYS = ("type", "format", "decimal_separator", "thousands_separator", "true_values", "false_values")


def _parse_cast(column: Any, spec: Any) -> CastSpec:
    where = f"transform.cast.{column}"
    _str(column, "transform.cast key")
    if isinstance(spec, str):
        spec = {"type": spec}
    data = _mapping(spec, where, _CAST_KEYS, ("type",))
    silver_type = parse_type(data["type"], f"{where}.type")
    kind = silver_type.kind

    def only_for(key: str, kinds: Sequence[str]) -> None:
        if data.get(key) is not None and kind not in kinds:
            raise InvalidJob(f"{where}.{key} is only valid for {', '.join(kinds)} (type is {silver_type})")

    only_for("format", ("date", "timestamp"))
    only_for("decimal_separator", NUMERIC_KINDS)
    only_for("thousands_separator", NUMERIC_KINDS)
    only_for("true_values", ("boolean",))
    only_for("false_values", ("boolean",))

    pattern = None
    fmt = _opt_str(data.get("format"), f"{where}.format")
    if kind in ("date", "timestamp"):
        if fmt is None:
            pattern = DEFAULT_DATE if kind == "date" else DEFAULT_TIMESTAMP
        else:
            pattern = compile_format(fmt, kind, f"{where}.format")

    def separator(key: str) -> str | None:
        value = data.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or len(value) != 1 or value.isdigit() or value in "+-":
            raise InvalidJob(f"{where}.{key} must be one non-digit character")
        return value

    decimal_sep = separator("decimal_separator") or "."
    thousands_sep = separator("thousands_separator")
    if thousands_sep is not None and thousands_sep == decimal_sep and kind in ("double", "decimal"):
        raise InvalidJob(f"{where}: thousands_separator and decimal_separator must differ")

    def tokens(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        value = data.get(key)
        if value is None:
            return default
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
            raise InvalidJob(f"{where}.{key} must be a non-empty list of strings (quote YAML yes/no/on/off)")
        return tuple(v.strip().lower() for v in value)

    true_values = tokens("true_values", DEFAULT_TRUE)
    false_values = tokens("false_values", DEFAULT_FALSE)
    overlap = sorted(set(true_values) & set(false_values))
    if overlap:
        raise InvalidJob(f"{where}: {', '.join(overlap)} is both a true and a false value")

    return CastSpec(column, silver_type, pattern, fmt, decimal_sep, thousands_sep, true_values, false_values)


def _parse_dedup(value: Any) -> Deduplicate | None:
    if value is None:
        return None
    data = _mapping(value, "deduplicate", ("keys", "order_by", "keep"), ("keys",))
    return Deduplicate(
        keys=_names(data["keys"], "deduplicate.keys", non_empty=True),
        order_by=_names(data.get("order_by"), "deduplicate.order_by", default=("_ingested_at",)) or ("_ingested_at",),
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
        value, "quality", ("on_cast_error", "rules", "max_rejected_rows", "max_rejected_ratio", "quarantine")
    )
    on_cast_error = _enum(data.get("on_cast_error"), "quality.on_cast_error", CAST_ERROR_ACTIONS, "fail")
    rules_raw = data.get("rules")
    if rules_raw is None:
        rules_raw = []
    if not isinstance(rules_raw, list):
        raise InvalidJob("quality.rules must be a list")
    rules: list[Rule] = []
    for index, item in enumerate(rules_raw):
        rules.extend(_parse_rule(item, f"quality.rules[{index}]"))
    names = [rule.name for rule in rules]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise InvalidJob(f"quality.rules: duplicate rule name(s) {', '.join(duplicated)}")

    ratio = data.get("max_rejected_ratio")
    if ratio is not None:
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 <= ratio <= 1:
            raise InvalidJob("quality.max_rejected_ratio must be a number between 0 and 1")
        ratio = float(ratio)

    quarantine = None
    if data.get("quarantine") is not None:
        q = _mapping(data["quarantine"], "quality.quarantine", ("path", "mode"), ("path",))
        quarantine = Quarantine(
            _location(q["path"], "quality.quarantine.path"),
            _enum(q.get("mode"), "quality.quarantine.mode", ("append", "overwrite"), "append"),
        )
    uses_quarantine = on_cast_error == "quarantine" or any(rule.action == "quarantine" for rule in rules)
    if uses_quarantine and quarantine is None:
        raise InvalidJob("quality.quarantine.path is required when an action is quarantine")

    return Quality(
        on_cast_error=on_cast_error,
        rules=tuple(rules),
        max_rejected_rows=_int(data.get("max_rejected_rows"), "quality.max_rejected_rows"),
        max_rejected_ratio=ratio,
        quarantine=quarantine,
    )


def _parse_rule(value: Any, where: str) -> list[Rule]:
    if not isinstance(value, dict) or "type" not in value:
        raise InvalidJob(f"{where} must be a mapping with a 'type'")
    rule_type = value["type"]
    if rule_type not in _RULE_KEYS:
        raise InvalidJob(f"{where}.type must be one of {', '.join(RULE_TYPES)}; got {rule_type!r}")
    allowed = ("type", "name", "action") + _RULE_KEYS[rule_type]
    data = _mapping(value, where, allowed)
    action = _enum(data.get("action"), f"{where}.action", ACTIONS, "fail")
    name = _opt_str(data.get("name"), f"{where}.name")

    if rule_type in ("not_null", "unique"):
        columns = _names(data.get("columns"), f"{where}.columns", non_empty=True)
        if rule_type == "not_null" and name is None:
            return [Rule("not_null", f"not_null:{column}", action, (column,)) for column in columns]
        return [Rule(rule_type, name or f"{rule_type}:{','.join(columns)}", action, columns)]

    if rule_type == "expression":
        if name is None:
            raise InvalidJob(f"{where}.name is required for expression rules")
        expression = _str(data.get("expression"), f"{where}.expression") if data.get("expression") is not None else None
        if expression is None:
            raise InvalidJob(f"{where}.expression is required")
        return [Rule("expression", name, action, expression=expression)]

    column = data.get("column")
    if column is None:
        raise InvalidJob(f"{where}.column is required")
    column = _str(column, f"{where}.column")
    default_name = f"{rule_type}:{column}"

    if rule_type == "accepted_values":
        values = data.get("values")
        if not isinstance(values, list) or not values:
            raise InvalidJob(f"{where}.values must be a non-empty list")
        scalars = tuple(_scalar(v, f"{where}.values[{i}]") for i, v in enumerate(values))
        return [Rule(rule_type, name or default_name, action, (column,), values=scalars)]

    if rule_type == "range":
        low = None if data.get("min") is None else _scalar(data["min"], f"{where}.min")
        high = None if data.get("max") is None else _scalar(data["max"], f"{where}.max")
        if low is None and high is None:
            raise InvalidJob(f"{where} needs min, max or both")
        inclusive = _bool(data.get("inclusive"), f"{where}.inclusive", True)
        return [Rule(rule_type, name or default_name, action, (column,), min=low, max=high, inclusive=inclusive)]

    pattern = data.get("pattern")
    if pattern is None:
        raise InvalidJob(f"{where}.pattern is required")
    return [Rule("regex", name or default_name, action, (column,), pattern=_str(pattern, f"{where}.pattern"))]


def _parse_audit(value: Any) -> Audit:
    data = _mapping(value, "audit", ("processed_at", "keep_lineage", "record_hash", "record_hash_columns"))
    record_hash = _bool(data.get("record_hash"), "audit.record_hash", False)
    columns = None
    if data.get("record_hash_columns") is not None:
        if not record_hash:
            raise InvalidJob("audit.record_hash_columns needs audit.record_hash: true")
        columns = _names(data["record_hash_columns"], "audit.record_hash_columns", non_empty=True)
        bad = [c for c in columns if c in AUDIT_COLUMNS]
        if bad:
            raise InvalidJob(f"audit.record_hash_columns cannot include {', '.join(bad)}")
    return Audit(
        processed_at=_bool(data.get("processed_at"), "audit.processed_at", True),
        keep_lineage=_bool(data.get("keep_lineage"), "audit.keep_lineage", True),
        record_hash=record_hash,
        record_hash_columns=columns,
    )


def _parse_target(value: Any, dedup: Deduplicate | None) -> Target:
    data = _mapping(value, "target", ("path", "mode", "merge_keys", "partition_by", "compression", "s3"), ("path",))
    mode = _enum(data.get("mode"), "target.mode", TARGET_MODES, "overwrite")
    partition_by = _names(data.get("partition_by"), "target.partition_by")
    merge_keys = None
    if data.get("merge_keys") is not None:
        if mode != "merge":
            raise InvalidJob("target.merge_keys is only valid with target.mode: merge")
        merge_keys = _names(data["merge_keys"], "target.merge_keys", non_empty=True)
    if mode == "merge" and merge_keys is None:
        if dedup is None:
            raise InvalidJob("target.mode merge needs target.merge_keys or deduplicate.keys")
        merge_keys = dedup.keys
    if mode == "overwrite_partitions" and not partition_by:
        raise InvalidJob("target.mode overwrite_partitions needs target.partition_by")
    bad = [c for c in partition_by if c in AUDIT_COLUMNS]
    if bad:
        raise InvalidJob(f"target.partition_by cannot use {', '.join(bad)}")
    return Target(
        location=_location(data["path"], "target.path"),
        mode=mode,
        merge_keys=merge_keys,
        partition_by=partition_by,
        compression=_enum(data.get("compression"), "target.compression", COMPRESSIONS, "snappy"),
        s3=_s3(data.get("s3"), "target.s3", _is_s3_path(data["path"])),
    )


def _parse_engine_options(value: Any, engine: str, validate: OptionsValidator | None) -> dict[str, Any]:
    data = _mapping(value, "engine_options", ENGINES)
    own = data.get(engine)
    if own is None:
        own = {}
    if not isinstance(own, dict):
        raise InvalidJob(f"engine_options.{engine} must be a mapping")
    return validate(own, f"engine_options.{engine}") if validate else dict(own)


def _cross_checks(source: Source, transform: Transform, quality: Quality, audit: Audit, target: Target) -> None:
    locations = [("source.path", source.location), ("target.path", target.location)]
    if quality.quarantine is not None:
        locations.append(("quality.quarantine.path", quality.quarantine.location))
    for i, (name_a, loc_a) in enumerate(locations):
        for name_b, loc_b in locations[i + 1 :]:
            if loc_a.contains(loc_b) or loc_b.contains(loc_a):
                raise InvalidJob(f"{name_a} and {name_b} must be different locations, neither inside the other")


# ------------------------------------------------------------------ option schema helper


def options_validator(schema: Mapping[str, tuple[str, Any]]) -> OptionsValidator:
    """Build a strict validator. ``schema`` maps key -> (kind, default) where kind is
    ``int``, ``str``, ``bool`` or ``map`` (string -> string)."""

    def validate(value: dict[str, Any], where: str) -> dict[str, Any]:
        data = _mapping(value, where, tuple(schema))
        out: dict[str, Any] = {}
        for key, (kind, default) in schema.items():
            item = data.get(key)
            if item is None:
                out[key] = default
            elif kind == "int":
                out[key] = _int(item, f"{where}.{key}", minimum=1)
            elif kind == "str":
                out[key] = _str(item, f"{where}.{key}")
            elif kind == "bool":
                out[key] = _bool(item, f"{where}.{key}", bool(default))
            elif kind == "map":
                if not isinstance(item, dict) or not all(isinstance(k, str) for k in item):
                    raise InvalidJob(f"{where}.{key} must be a mapping of string keys")
                out[key] = {k: v if isinstance(v, str) else json.dumps(v) for k, v in item.items()}
            else:  # pragma: no cover - programming error
                raise ValueError(kind)
        return out

    return validate
