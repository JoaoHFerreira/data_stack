"""Job file of the CDC applier (spec: cdc/CDC_SPEC.md).

Validation is strict and happens before any I/O: an unknown key, a missing field or a bad
value raises :class:`InvalidJobError` (exit code 2). The only lenient place is
``engine_options``: this engine validates its own entry (``cdc-applier``) and ignores the
others, so one job file can carry tuning for several engines.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ENGINE = "cdc-applier"
CONNECTORS = ("postgres", "mysql")
DELETE_MODES = ("hard", "soft")
OFFSET_RESETS = ("earliest", "latest")
COMPRESSIONS = ("snappy", "zstd", "gzip", "lz4", "none")
MAINTENANCE_STRATEGIES = ("compact", "zorder")

# metadata columns written by the applier; a source column may not use these names
META_SOURCE = "_source"
META_PROCESSED_AT = "_silver_processed_at"
META_OP = "_cdc_op"
META_POSITION = "_cdc_position"
META_SOURCE_TS = "_cdc_source_ts"
META_DELETED = "_deleted"
META_DELETED_AT = "_deleted_at"
RESERVED_COLUMNS = (
    META_SOURCE,
    META_PROCESSED_AT,
    META_OP,
    META_POSITION,
    META_SOURCE_TS,
    META_DELETED,
    META_DELETED_AT,
)

# librdkafka properties the applier owns: overriding them would break its guarantees
PROTECTED_KAFKA_PROPERTIES = (
    "bootstrap.servers",
    "group.id",
    "enable.auto.commit",
    "enable.auto.offset.store",
    "enable.partition.eof",
    "isolation.level",
    "auto.offset.reset",
)

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DURATION_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


class InvalidJobError(ValueError):
    """The job file is invalid (exit code 2)."""


@dataclass(frozen=True)
class S3Config:
    endpoint_url: str | None = None
    region: str = "us-east-1"
    allow_http: bool = False


@dataclass(frozen=True)
class KafkaConfig:
    bootstrap_servers: str
    group_id: str
    auto_offset_reset: str = "earliest"
    security_protocol: str | None = None
    sasl_mechanism: str | None = None
    sasl_username_env: str | None = None
    sasl_password_env: str | None = None
    properties: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TableConfig:
    name: str
    topic: str
    path: str
    delete_mode: str
    primary_key: tuple[str, ...] = ()
    partition_by: tuple[str, ...] = ()
    table_properties: Mapping[str, str] = field(default_factory=dict)
    changelog_path: str | None = None


@dataclass(frozen=True)
class ApplyConfig:
    delete_mode: str = "hard"
    max_batch_messages: int = 10000
    max_batch_seconds: float = 5.0
    position_guard: bool = True


@dataclass(frozen=True)
class MaintenanceConfig:
    optimize_every_seconds: int | None = 3600
    vacuum_every_seconds: int | None = 86400
    vacuum_retention_hours: int = 168
    target_file_size_mb: int = 128
    strategy: str = "compact"


@dataclass(frozen=True)
class EngineOptions:
    streamed_exec: bool = False
    compression: str = "zstd"
    compression_level: int | None = None
    commit_retries: int = 5


@dataclass(frozen=True)
class Job:
    connector: str
    kafka: KafkaConfig
    tables: tuple[TableConfig, ...]
    apply: ApplyConfig
    maintenance: MaintenanceConfig
    s3: S3Config
    engine: EngineOptions

    def table_for_topic(self, topic: str) -> TableConfig:
        for table in self.tables:
            if table.topic == topic:
                return table
        raise KeyError(topic)


def load_job(path: str | None = None, text: str | None = None) -> Job:
    """Read a job from a YAML/JSON file or from a JSON string and validate it."""
    if (path is None) == (text is None):
        raise InvalidJobError("exactly one of --job / --job-json is required")
    if path is not None:
        try:
            raw_text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise InvalidJobError(f"cannot read job file {path}: {exc.strerror}") from None
        try:
            raw = yaml.safe_load(raw_text)
        except yaml.YAMLError as exc:
            raise InvalidJobError(f"{path}: invalid YAML: {exc}") from None
    else:
        try:
            raw = json.loads(text or "")
        except ValueError as exc:
            raise InvalidJobError(f"--job-json: invalid JSON: {exc}") from None
    return parse_job(raw)


def parse_job(raw: Any) -> Job:
    root = _mapping(raw, "job")
    _keys(
        root,
        "job",
        required=("version", "source", "kafka", "tables"),
        optional=("apply", "maintenance", "s3", "engine_options"),
    )
    if root["version"] != 1 or isinstance(root["version"], bool):
        raise InvalidJobError(f"version: must be 1, got {root['version']!r}")

    source = _mapping(root["source"], "source")
    _keys(source, "source", required=("connector",))
    connector = _choice(source["connector"], CONNECTORS, "source.connector")

    kafka = _parse_kafka(root["kafka"])
    apply = _parse_apply(root.get("apply"))
    tables = _parse_tables(root["tables"], apply.delete_mode)
    maintenance = _parse_maintenance(root.get("maintenance"))
    s3 = _parse_s3(root.get("s3"))
    engine = _parse_engine_options(root.get("engine_options"))
    return Job(
        connector=connector,
        kafka=kafka,
        tables=tables,
        apply=apply,
        maintenance=maintenance,
        s3=s3,
        engine=engine,
    )


def _parse_kafka(raw: Any) -> KafkaConfig:
    kafka = _mapping(raw, "kafka")
    _keys(
        kafka,
        "kafka",
        required=("bootstrap_servers", "group_id"),
        optional=(
            "auto_offset_reset",
            "security_protocol",
            "sasl_mechanism",
            "sasl_username_env",
            "sasl_password_env",
            "properties",
        ),
    )
    properties = _mapping(kafka.get("properties") or {}, "kafka.properties")
    for key, value in properties.items():
        if key in PROTECTED_KAFKA_PROPERTIES:
            raise InvalidJobError(
                f"kafka.properties: {key!r} is managed by the applier and cannot be overridden"
            )
        if not isinstance(value, (str, int, float, bool)):
            raise InvalidJobError(f"kafka.properties.{key}: must be a scalar")
    sasl_mechanism = _opt_str(kafka.get("sasl_mechanism"), "kafka.sasl_mechanism")
    if sasl_mechanism and not (kafka.get("sasl_username_env") and kafka.get("sasl_password_env")):
        raise InvalidJobError("kafka.sasl_mechanism needs sasl_username_env and sasl_password_env")
    return KafkaConfig(
        bootstrap_servers=_str(kafka["bootstrap_servers"], "kafka.bootstrap_servers"),
        group_id=_str(kafka["group_id"], "kafka.group_id"),
        auto_offset_reset=_choice(
            kafka.get("auto_offset_reset", "earliest"), OFFSET_RESETS, "kafka.auto_offset_reset"
        ),
        security_protocol=_opt_str(kafka.get("security_protocol"), "kafka.security_protocol"),
        sasl_mechanism=sasl_mechanism,
        sasl_username_env=_opt_str(kafka.get("sasl_username_env"), "kafka.sasl_username_env"),
        sasl_password_env=_opt_str(kafka.get("sasl_password_env"), "kafka.sasl_password_env"),
        properties=dict(properties),
    )


def _parse_apply(raw: Any) -> ApplyConfig:
    apply = _mapping(raw or {}, "apply")
    _keys(
        apply, "apply", optional=("delete_mode", "max_batch_messages", "max_batch_seconds", "position_guard")
    )
    return ApplyConfig(
        delete_mode=_choice(apply.get("delete_mode", "hard"), DELETE_MODES, "apply.delete_mode"),
        max_batch_messages=_int(
            apply.get("max_batch_messages", 10000), "apply.max_batch_messages", minimum=1
        ),
        max_batch_seconds=_number(
            apply.get("max_batch_seconds", 5.0), "apply.max_batch_seconds", minimum=0.05
        ),
        position_guard=_bool(apply.get("position_guard", True), "apply.position_guard"),
    )


def _parse_tables(raw: Any, default_delete_mode: str) -> tuple[TableConfig, ...]:
    if not isinstance(raw, list) or not raw:
        raise InvalidJobError("tables: must be a non-empty list")
    parser = _TableParser(default_delete_mode)
    return tuple(parser.parse(item, f"tables[{index}]") for index, item in enumerate(raw))


class _TableParser:
    """Parses the ``tables`` entries; names, topics and target paths must be unique across them."""

    def __init__(self, default_delete_mode: str) -> None:
        self.default_delete_mode = default_delete_mode
        self.seen: dict[str, set[str]] = {"name": set(), "topic": set(), "target.path": set()}

    def parse(self, item: Any, where: str) -> TableConfig:
        table = _mapping(item, where)
        _keys(
            table,
            where,
            required=("name", "topic", "target"),
            optional=("primary_key", "delete_mode", "changelog"),
        )
        name = _str(table["name"], f"{where}.name")
        if not _NAME_RE.match(name):
            raise InvalidJobError(f"{where}.name: {name!r} may only use letters, digits, '_' and '-'")
        topic = _str(table["topic"], f"{where}.topic")
        target = _mapping(table["target"], f"{where}.target")
        _keys(target, f"{where}.target", required=("path",), optional=("partition_by", "table_properties"))
        path = _path(target["path"], f"{where}.target.path")
        changelog_path = self._changelog_path(table.get("changelog"), where, path)
        for kind, value in (("name", name), ("topic", topic), ("target.path", path)):
            self._claim(kind, value, where)
        primary_key = _str_list(table.get("primary_key") or [], f"{where}.primary_key")
        partition_by = _str_list(target.get("partition_by") or [], f"{where}.target.partition_by")
        _reject_reserved(primary_key + partition_by, where)
        properties = _mapping(target.get("table_properties") or {}, f"{where}.target.table_properties")
        return TableConfig(
            name=name,
            topic=topic,
            path=path,
            delete_mode=_choice(
                table.get("delete_mode", self.default_delete_mode), DELETE_MODES, f"{where}.delete_mode"
            ),
            primary_key=tuple(primary_key),
            partition_by=tuple(partition_by),
            table_properties={str(k): str(v) for k, v in properties.items()},
            changelog_path=changelog_path,
        )

    @staticmethod
    def _changelog_path(raw: Any, where: str, target_path: str) -> str | None:
        if raw is None:
            return None
        changelog = _mapping(raw, f"{where}.changelog")
        _keys(changelog, f"{where}.changelog", required=("path",))
        path = _path(changelog["path"], f"{where}.changelog.path")
        if path.rstrip("/") == target_path.rstrip("/"):
            raise InvalidJobError(f"{where}.changelog.path: must differ from target.path")
        return path

    def _claim(self, kind: str, value: str, where: str) -> None:
        if value in self.seen[kind]:
            raise InvalidJobError(f"{where}.{kind}: {value!r} is used by another table")
        self.seen[kind].add(value)


def _reject_reserved(columns: list[str], where: str) -> None:
    for column in columns:
        if column in RESERVED_COLUMNS:
            raise InvalidJobError(f"{where}: {column!r} is a reserved metadata column")


def _parse_maintenance(raw: Any) -> MaintenanceConfig:
    maint = _mapping(raw or {}, "maintenance")
    _keys(
        maint,
        "maintenance",
        optional=(
            "optimize_every",
            "vacuum_every",
            "vacuum_retention_hours",
            "target_file_size_mb",
            "strategy",
        ),
    )
    return MaintenanceConfig(
        optimize_every_seconds=_duration(maint.get("optimize_every", "1h"), "maintenance.optimize_every"),
        vacuum_every_seconds=_duration(maint.get("vacuum_every", "24h"), "maintenance.vacuum_every"),
        vacuum_retention_hours=_int(
            maint.get("vacuum_retention_hours", 168), "maintenance.vacuum_retention_hours", minimum=0
        ),
        target_file_size_mb=_int(
            maint.get("target_file_size_mb", 128), "maintenance.target_file_size_mb", minimum=1
        ),
        strategy=_choice(maint.get("strategy", "compact"), MAINTENANCE_STRATEGIES, "maintenance.strategy"),
    )


def _parse_s3(raw: Any) -> S3Config:
    """What the job leaves out comes from the environment, like in the processors
    (k8s/RUNTIME_CONTRACT.md). delta-rs reads these variables itself, pyarrow does not."""
    s3 = _mapping(raw or {}, "s3")
    _keys(s3, "s3", optional=("endpoint_url", "region", "allow_http"))
    env_endpoint = _first_env("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL")
    env_region = _first_env("AWS_REGION", "AWS_DEFAULT_REGION") or "us-east-1"
    env_allow_http = (_first_env("AWS_ALLOW_HTTP") or "").lower() == "true"
    return S3Config(
        endpoint_url=_opt_str(s3.get("endpoint_url", env_endpoint), "s3.endpoint_url"),
        region=_str(s3.get("region", env_region), "s3.region"),
        allow_http=_bool(s3.get("allow_http", env_allow_http), "s3.allow_http"),
    )


def _first_env(*names: str) -> str | None:
    return next((os.environ[name] for name in names if os.environ.get(name)), None)


def _parse_engine_options(raw: Any) -> EngineOptions:
    options = _mapping(raw or {}, "engine_options")
    mine = _mapping(options.get(ENGINE) or {}, f"engine_options.{ENGINE}")
    where = f"engine_options.{ENGINE}"
    _keys(mine, where, optional=("streamed_exec", "compression", "compression_level", "commit_retries"))
    level = mine.get("compression_level")
    return EngineOptions(
        streamed_exec=_bool(mine.get("streamed_exec", False), f"{where}.streamed_exec"),
        compression=_choice(mine.get("compression", "zstd"), COMPRESSIONS, f"{where}.compression"),
        compression_level=None if level is None else _int(level, f"{where}.compression_level", minimum=1),
        commit_retries=_int(mine.get("commit_retries", 5), f"{where}.commit_retries", minimum=0),
    )


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InvalidJobError(f"{where}: must be a mapping")
    return value


def _keys(
    value: dict[str, Any], where: str, required: tuple[str, ...] = (), optional: tuple[str, ...] = ()
) -> None:
    unknown = sorted(set(value) - set(required) - set(optional))
    if unknown:
        raise InvalidJobError(
            f"{where}: unknown key(s) {', '.join(map(repr, unknown))}; "
            f"allowed: {', '.join(required + optional)}"
        )
    missing = [key for key in required if value.get(key) is None]
    if missing:
        raise InvalidJobError(f"{where}: missing required key(s) {', '.join(map(repr, missing))}")


def _str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidJobError(f"{where}: must be a non-empty string")
    return value


def _opt_str(value: Any, where: str) -> str | None:
    return None if value is None else _str(value, where)


def _str_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise InvalidJobError(f"{where}: must be a list of column names")
    if len(set(value)) != len(value):
        raise InvalidJobError(f"{where}: duplicate column names")
    return list(value)


def _choice(value: Any, choices: tuple[str, ...], where: str) -> str:
    if value not in choices:
        raise InvalidJobError(f"{where}: must be one of {', '.join(choices)}, got {value!r}")
    return value


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise InvalidJobError(f"{where}: must be true or false")
    return value


def _int(value: Any, where: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidJobError(f"{where}: must be an integer")
    if minimum is not None and value < minimum:
        raise InvalidJobError(f"{where}: must be >= {minimum}")
    return value


def _number(value: Any, where: str, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidJobError(f"{where}: must be a number")
    if minimum is not None and value < minimum:
        raise InvalidJobError(f"{where}: must be >= {minimum}")
    return float(value)


def _duration(value: Any, where: str) -> int | None:
    """'90s', '5m', '1h30m', '2d', a number of seconds, or null/0 (disabled)."""
    if value is None or value == 0:
        return None
    if isinstance(value, bool):
        raise InvalidJobError(f"{where}: {value!r} is not a duration")
    if isinstance(value, (int, float)):
        if value < 0:
            raise InvalidJobError(f"{where}: must not be negative")
        return int(value)
    text = str(value).strip()
    match = _DURATION_RE.match(text)
    if not text or not match:
        raise InvalidJobError(
            f"{where}: {value!r} is not a duration (use e.g. 90, '30s', '5m', '1h', '2d', or null)"
        )
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    total = days * 86400 + hours * 3600 + minutes * 60 + seconds
    return total or None


def _path(value: Any, where: str) -> str:
    text = _str(value, where)
    if "://" in text:
        scheme = text.split("://", 1)[0]
        if scheme not in ("s3", "file"):
            raise InvalidJobError(
                f"{where}: unsupported scheme {scheme!r} (use a local path, file:// or s3://)"
            )
        if scheme == "s3" and len(text) <= len("s3://") or text.startswith("s3:///"):
            raise InvalidJobError(f"{where}: s3:// path needs a bucket")
    return text


def secret_from_env(name: str | None) -> str | None:
    """Read a secret from the env var *name* (the job only ever names the variable)."""
    if not name:
        return None
    value = os.environ.get(name)
    if value is None:
        raise InvalidJobError(f"environment variable {name} is not set")
    return value
