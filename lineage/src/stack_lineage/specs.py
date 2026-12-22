"""The two job specs, as far as lineage needs them.

The engines validate a job; this module only refuses what it would misread. A key it does not know
could change what the job does, so such a job has no lineage until this file learns the key
(``tests/unit/test_specs.py`` compares the keys with the specs).
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from stack_lineage.errors import LineageError
from stack_lineage.model import Column, Dataset

INGESTED_AT = "_ingested_at"
SOURCE = "_source"
PROCESSED_AT = "_silver_processed_at"
RECORD_HASH = "_record_hash"
REJECTION_REASON = "_rejection_reason"
BRONZE_METADATA = (INGESTED_AT, SOURCE)
AUDIT_COLUMNS = (*BRONZE_METADATA, PROCESSED_AT, RECORD_HASH)

DEFAULT_PORTS = {"postgres": 5432, "mysql": 3306}
REMOVING_ACTIONS = ("drop", "quarantine")


def _keys(*names: str, **sections: Any) -> dict[str, Any]:
    """The keys of one block; a key with a value here is a block of its own."""
    return {**dict.fromkeys(names), **sections}


_S3 = _keys("endpoint_url", "region", "allow_http")

BRONZE_KEYS = _keys(
    "version",
    "engine_options",
    run_log=_keys("path"),
    source=_keys("type", "host", "port", "database", "user", "password_env", "table", "query", "fetch_size"),
    target=_keys("path", "mode", "compression", "partition_by", "add_metadata_columns", s3=_S3),
)
SILVER_KEYS = _keys(
    "version",
    "engine_options",
    run_log=_keys("path"),
    source=_keys("path", "where", s3=_S3),
    transform=_keys(
        *("select", "exclude", "rename", "snake_case", "trim", "empty_to_null", "null_values"),
        *("lowercase", "uppercase", "cast", "defaults", "filters"),
    ),
    deduplicate=_keys("keys", "order_by", "keep"),
    quality=_keys(
        *("on_cast_error", "rules", "max_rejected_rows", "max_rejected_ratio"),
        quarantine=_keys("path", "mode"),
        results=_keys("path", "run_id"),
    ),
    audit=_keys("processed_at", "keep_lineage", "record_hash", "record_hash_columns"),
    target=_keys("path", "mode", "merge_keys", "partition_by", "compression", s3=_S3),
)
RULE_KEYS = {
    "not_null": ("columns",),
    "unique": ("columns",),
    "accepted_values": ("column", "values"),
    "range": ("column", "min", "max", "inclusive"),
    "regex": ("column", "pattern"),
    "expression": ("expression",),
}


def lake_dataset(path: str) -> Dataset:
    """``s3://bucket/prefix`` or a local folder, under OpenLineage's naming rules."""
    text = path.strip()
    if text.startswith("s3://"):
        bucket, _, prefix = text[len("s3://") :].strip("/").partition("/")
        return Dataset(f"s3://{bucket}", prefix)
    return Dataset("file", os.path.abspath(text.removeprefix("file://")))


def job_name(layer: str, dataset: Dataset) -> str:
    """``silver.commerce.orders``: the layer and the folders below it, whoever runs the job."""
    folders = [part for part in dataset.name.split("/") if part]
    if layer in folders:
        below = folders[::-1].index(layer)
        folders = folders[len(folders) - below :]
    elif dataset.namespace == "file":
        folders = folders[-2:]
    return ".".join([layer, *folders])


def snake_case(name: str) -> str:
    """The algorithm of SILVER_JOB_SPEC.md, "select, exclude, rename, snake_case"."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", ascii_name)
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words)
    return re.sub(r"[^A-Za-z0-9]+", "_", words).strip("_").lower()


@dataclass(frozen=True)
class BronzeJob:
    raw: Mapping[str, Any]
    source_type: str
    server: str  # host:port
    database: str
    table: str | None
    query: str | None
    target: Dataset
    adds_metadata: bool

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> BronzeJob:
        _refuse_unknown_keys(raw, BRONZE_KEYS, "")
        source, target = _section(raw, "source"), _section(raw, "target")
        kind = source.get("type")
        if kind not in DEFAULT_PORTS:
            raise LineageError(f"source.type must be postgres or mysql, not {kind!r}")
        table, query = source.get("table"), source.get("query")
        if (table is None) == (query is None):
            raise LineageError("source needs exactly one of table and query")
        return cls(
            raw=raw,
            source_type=kind,
            server=f"{_text(source, 'host')}:{source.get('port') or DEFAULT_PORTS[kind]}",
            database=_text(source, "database"),
            table=table,
            query=query,
            target=lake_dataset(_text(target, "path")),
            adds_metadata=target.get("add_metadata_columns") is not False,
        )

    @property
    def name(self) -> str:
        return job_name("bronze", self.target)

    def table_dataset(self, schema: str | None, table: str) -> Dataset:
        """PostgreSQL tables without a schema are named under ``public``, its default."""
        namespace = f"{self.source_type}://{self.server}"
        if self.source_type == "postgres":
            return Dataset(namespace, f"{self.database}.{schema or 'public'}.{table}")
        return Dataset(namespace, f"{schema or self.database}.{table}")

    def source_table(self) -> Dataset:
        schema, _, table = (self.table or "").rpartition(".")
        return self.table_dataset(schema or None, table)


@dataclass(frozen=True)
class Rule:
    type: str
    name: str
    action: str
    columns: tuple[str, ...]  # empty for an expression
    expression: str | None = None

    @property
    def removes_rows(self) -> bool:
        return self.action in REMOVING_ACTIONS


@dataclass(frozen=True)
class Deduplicate:
    keys: tuple[str, ...]
    order_by: tuple[str, ...]


@dataclass(frozen=True)
class SilverJob:
    raw: Mapping[str, Any]
    source: Dataset
    target: Dataset
    target_mode: str
    quarantine: Dataset | None
    where: str | None
    select: tuple[str, ...] | None
    exclude: tuple[str, ...]
    rename: Mapping[str, str]
    snake_case: bool
    cleaning: Mapping[str, tuple[str, ...] | None]  # step -> its columns, None: every string column
    cast: Mapping[str, str]  # column -> type
    defaults: tuple[str, ...]
    filters: tuple[str, ...]
    deduplicate: Deduplicate | None
    on_cast_error: str
    rules: tuple[Rule, ...]
    adds_processed_at: bool
    keeps_lineage: bool
    hashes: bool
    hash_columns: tuple[str, ...] | None

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> SilverJob:
        _refuse_unknown_keys(raw, SILVER_KEYS, "")
        source, target = _section(raw, "source"), _section(raw, "target")
        transform, audit = _section(raw, "transform"), _section(raw, "audit")
        quality = _section(raw, "quality")
        quarantine = _section(quality, "quarantine")
        return cls(
            raw=raw,
            source=lake_dataset(_text(source, "path")),
            target=lake_dataset(_text(target, "path")),
            target_mode=target.get("mode") or "overwrite",
            quarantine=lake_dataset(_text(quarantine, "path")) if quarantine else None,
            where=source.get("where"),
            select=_optional_names(transform, "select"),
            exclude=_names(transform, "exclude"),
            rename=dict(_section(transform, "rename")),
            snake_case=transform.get("snake_case") is True,
            cleaning=_cleaning(transform),
            cast={name: _cast_type(spec) for name, spec in _section(transform, "cast").items()},
            defaults=tuple(_section(transform, "defaults")),
            filters=_names(transform, "filters"),
            deduplicate=_deduplicate(raw),
            on_cast_error=quality.get("on_cast_error") or "fail",
            rules=_rules(quality.get("rules")),
            adds_processed_at=audit.get("processed_at") is not False,
            keeps_lineage=audit.get("keep_lineage") is not False,
            hashes=audit.get("record_hash") is True,
            hash_columns=_optional_names(audit, "record_hash_columns"),
        )

    @property
    def name(self) -> str:
        return job_name("silver", self.target)

    @property
    def target_holds_one_run(self) -> bool:
        """The other modes keep rows of earlier runs."""
        return self.target_mode in ("overwrite", "error_if_exists")

    def silver_name(self, bronze_name: str) -> str:
        if bronze_name in self.rename:
            return self.rename[bronze_name]
        if self.snake_case and not bronze_name.startswith("_"):
            return snake_case(bronze_name)
        return bronze_name


Job = BronzeJob | SilverJob


def parse_job(raw: Any) -> Job:
    source = raw.get("source") if isinstance(raw, Mapping) else None
    if not isinstance(source, Mapping) or raw.get("version") != 1:
        raise LineageError("this is not a job of BRONZE_JOB_SPEC.md or SILVER_JOB_SPEC.md, version 1")
    return SilverJob.parse(raw) if "path" in source else BronzeJob.parse(raw)


@dataclass(frozen=True)
class ResultColumn:
    """One entry of ``columns`` in a result line."""

    column: Column
    source: str | None  # silver only: the bronze name, None for a generated column


def result_columns(result: Mapping[str, Any]) -> tuple[ResultColumn, ...] | None:
    """None when the image that wrote the line did not list the columns yet."""
    listed = result.get("columns")
    if listed is None:
        return None
    try:
        return tuple(ResultColumn(Column(c["name"], c["type"]), c.get("source")) for c in listed)
    except (AttributeError, TypeError, KeyError):
        raise LineageError("the result line has a `columns` entry without name and type") from None


def _refuse_unknown_keys(value: Any, known: Mapping[str, Any], where: str) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping):
        raise LineageError(f"{where or 'the job'} must be a mapping")
    for key, item in value.items():
        path = f"{where}.{key}" if where else str(key)
        if key not in known:
            raise LineageError(f"unknown key {path}: it may change what the job does")
        if known[key] is not None:
            _refuse_unknown_keys(item, known[key], path)


def _section(parent: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = parent.get(key)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise LineageError(f"{key} must be a mapping")
    return value


def _text(parent: Mapping[str, Any], key: str) -> str:
    value = parent.get(key)
    if not isinstance(value, str) or not value.strip():
        raise LineageError(f"{key} must be a non-empty string")
    return value


def _optional_names(parent: Mapping[str, Any], key: str) -> tuple[str, ...] | None:
    value = parent.get(key)
    if value is None:
        return None
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise LineageError(f"{key} must be a list of strings")
    return tuple(value)


def _names(parent: Mapping[str, Any], key: str) -> tuple[str, ...]:
    return _optional_names(parent, key) or ()


def _cleaning(transform: Mapping[str, Any]) -> dict[str, tuple[str, ...] | None]:
    """The cleaning steps in the order in which they run."""
    steps: dict[str, tuple[str, ...] | None] = {}
    for step in ("trim", "null_values", "empty_to_null", "lowercase", "uppercase"):
        if not transform.get(step):
            continue
        everywhere = transform[step] is True or step == "null_values"
        steps[step] = None if everywhere else _names(transform, step)
    return steps


def _cast_type(spec: Any) -> str:
    kind = spec.get("type") if isinstance(spec, Mapping) else spec
    if not isinstance(kind, str):
        raise LineageError("transform.cast needs a type for every column")
    return kind.replace(" ", "")


def _deduplicate(raw: Mapping[str, Any]) -> Deduplicate | None:
    if raw.get("deduplicate") is None:
        return None
    block = _section(raw, "deduplicate")
    return Deduplicate(_names(block, "keys"), _names(block, "order_by") or (INGESTED_AT,))


def _rules(value: Any) -> tuple[Rule, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise LineageError("quality.rules must be a list")
    return tuple(rule for item in value for rule in _parse_rule(item))


def _parse_rule(item: Any) -> list[Rule]:
    kind = item.get("type") if isinstance(item, Mapping) else None
    if kind not in RULE_KEYS:
        raise LineageError(f"quality.rules: unknown rule type {kind!r}")
    _refuse_unknown_keys(item, _keys("type", "name", "action", *RULE_KEYS[kind]), "quality.rules")
    action, name = item.get("action") or "fail", item.get("name")
    if kind == "expression":
        return [Rule(kind, _text(item, "name"), action, (), _text(item, "expression"))]
    columns = _names(item, "columns") or (_text(item, "column"),)
    if kind == "not_null" and name is None:
        return [Rule(kind, f"not_null:{column}", action, (column,)) for column in columns]
    return [Rule(kind, name or f"{kind}:{','.join(columns)}", action, columns)]
