"""The job specs, as far as lineage needs them.

The engines validate a job; this module only refuses what it would misread. A key it does not know
could change what the job does, so such a job has no lineage until this file learns the key
(``tests/unit/test_specs.py`` compares the keys with the specs).
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from stack_lineage.errors import LineageError
from stack_lineage.model import Column, Dataset

INGESTED_AT = "_ingested_at"
SOURCE = "_source"
PROCESSED_AT = "_silver_processed_at"
RECORD_HASH = "_record_hash"
REJECTION_REASON = "_rejection_reason"
BRONZE_METADATA = (INGESTED_AT, SOURCE)
GOLD_PROCESSED_AT = "_gold_processed_at"
AUDIT_COLUMNS = (*BRONZE_METADATA, PROCESSED_AT, RECORD_HASH)

# Written by the CDC applier; it refuses a source column with one of these names.
CDC_OP, CDC_POSITION, CDC_SOURCE_TS = "_cdc_op", "_cdc_position", "_cdc_source_ts"
CDC_DELETED = "_deleted"
CDC_SOFT_DELETE = (CDC_DELETED, "_deleted_at")
CDC_METADATA = (SOURCE, PROCESSED_AT, CDC_OP, CDC_POSITION, CDC_SOURCE_TS, *CDC_SOFT_DELETE)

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
CDC_KEYS = _keys(
    *("version", "tables", "engine_options"),
    source=_keys("connector"),
    kafka=_keys(
        *("bootstrap_servers", "group_id", "auto_offset_reset", "security_protocol", "sasl_mechanism"),
        *("sasl_username_env", "sasl_password_env", "properties"),
    ),
    apply=_keys("delete_mode", "max_batch_messages", "max_batch_seconds", "position_guard"),
    maintenance=_keys(
        *("optimize_every", "vacuum_every", "vacuum_retention_hours", "target_file_size_mb", "strategy")
    ),
    s3=_S3,
)
GOLD_KEYS = _keys(
    *("version", "query", "keys"),
    inputs=None,  # a name of the query -> GOLD_INPUT_KEYS
    quality=_keys("rules", "allow_empty", results=_keys("path", "run_id")),
    target=_keys("path", "compression"),
    s3=_S3,
)
GOLD_INPUT_KEYS = _keys("path")
CDC_TABLE_KEYS = _keys(
    *("name", "topic", "primary_key", "delete_mode"),
    target=_keys("path", "partition_by", "table_properties"),
    changelog=_keys("path"),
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


def table_dataset(kind: str, server: str, database: str, schema: str | None, table: str) -> Dataset:
    """A table of a source. In MySQL a schema is a database; PostgreSQL's default is ``public``."""
    if kind == "postgres":
        return Dataset(f"{kind}://{server}", f"{database}.{schema or 'public'}.{table}")
    return Dataset(f"{kind}://{server}", f"{schema or database}.{table}")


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
    layer: ClassVar[str] = "bronze"

    raw: Mapping[str, Any]
    source_type: str
    server: str  # host:port
    database: str
    table: str | None
    query: str | None
    target: Dataset
    partition_by: tuple[str, ...]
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
            partition_by=_names(target, "partition_by"),
            adds_metadata=target.get("add_metadata_columns") is not False,
        )

    @property
    def name(self) -> str:
        return job_name(self.layer, self.target)

    @property
    def inputs(self) -> tuple[Dataset, ...]:
        """Known without the query, whose tables only its text tells."""
        return () if self.table is None else (self.source_table(),)

    def table_dataset(self, schema: str | None, table: str) -> Dataset:
        return table_dataset(self.source_type, self.server, self.database, schema, table)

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
    layer: ClassVar[str] = "silver"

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
        return job_name(self.layer, self.target)

    @property
    def inputs(self) -> tuple[Dataset, ...]:
        return (self.source,)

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


@dataclass(frozen=True)
class TopicSource:
    """The table behind a topic of change events, or the reason why it is ``unknown``."""

    table: Dataset | None = None
    unknown: str | None = None
    missing_rows: tuple[str, ...] = ()  # why the topic may not hold every row of the table
    left_out: tuple[str, ...] = ()  # columns of the table that the connector does not send


@dataclass(frozen=True)
class CdcTable:
    """One table of a CDC applier job (cdc/CDC_SPEC.md): one topic to one Delta table."""

    layer: ClassVar[str] = "silver"

    raw: Mapping[str, Any]  # the whole job
    connector: str  # postgres or mysql
    topic: str
    target: Dataset
    changelog: Dataset | None
    named_columns: tuple[str, ...]  # the few that the job names
    primary_key: tuple[str, ...]  # empty: the key of the source table
    marks_deleted: bool  # delete_mode soft
    reads_from_latest: bool
    source: TopicSource

    @property
    def name(self) -> str:
        return job_name(self.layer, self.target)

    @property
    def inputs(self) -> tuple[Dataset, ...]:
        return () if self.source.table is None else (self.source.table,)

    @property
    def missing_rows(self) -> tuple[str, ...]:
        """What the connector or the job leaves out on purpose."""
        if not self.reads_from_latest:
            return self.source.missing_rows
        reason = "auto_offset_reset latest: changes from before the first run of the applier are left out"
        return (*self.source.missing_rows, reason)


SourceFinder = Callable[[str, str], TopicSource]  # connector type and topic -> the table


def parse_cdc_job(raw: Any, find_source: SourceFinder) -> tuple[CdcTable, ...]:
    if not isinstance(raw, Mapping) or raw.get("version") != 1 or not isinstance(raw.get("tables"), list):
        raise LineageError("this is not a job of CDC_SPEC.md, version 1")
    _refuse_unknown_keys(raw, CDC_KEYS, "")
    return tuple(_parse_cdc_table(raw, item, find_source) for item in raw["tables"])


def _parse_cdc_table(raw: Mapping[str, Any], item: Any, find_source: SourceFinder) -> CdcTable:
    _refuse_unknown_keys(item or None, CDC_TABLE_KEYS, "tables")
    connector = _text(_section(raw, "source"), "connector")
    if connector not in DEFAULT_PORTS:
        raise LineageError(f"source.connector must be postgres or mysql, not {connector!r}")
    topic, target, changelog = _text(item, "topic"), _section(item, "target"), _section(item, "changelog")
    primary_key = _names(item, "primary_key")
    return CdcTable(
        raw=raw,
        connector=connector,
        topic=topic,
        target=lake_dataset(_text(target, "path")),
        changelog=lake_dataset(_text(changelog, "path")) if changelog else None,
        named_columns=tuple(dict.fromkeys([*primary_key, *_names(target, "partition_by")])),
        primary_key=primary_key,
        marks_deleted=(item.get("delete_mode") or _section(raw, "apply").get("delete_mode")) == "soft",
        reads_from_latest=_section(raw, "kafka").get("auto_offset_reset") == "latest",
        source=find_source(connector, topic),
    )


@dataclass(frozen=True)
class GoldJob:
    layer: ClassVar[str] = "gold"

    raw: Mapping[str, Any]
    tables: Mapping[str, Dataset]  # name in the query, in lower case -> silver dataset
    query: str
    target: Dataset

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> GoldJob:
        """The rules of a gold job only stop it: they change no value and remove no row."""
        _refuse_unknown_keys(raw, GOLD_KEYS, "")
        inputs = _section(raw, "inputs")
        for name in inputs:
            _refuse_unknown_keys(_section(inputs, name), GOLD_INPUT_KEYS, f"inputs.{name}")
        return cls(
            raw=raw,
            tables={name.lower(): lake_dataset(_text(_section(inputs, name), "path")) for name in inputs},
            query=_text(raw, "query"),
            target=lake_dataset(_text(_section(raw, "target"), "path")),
        )

    @property
    def name(self) -> str:
        return job_name(self.layer, self.target)

    @property
    def inputs(self) -> tuple[Dataset, ...]:
        return tuple(dict.fromkeys(self.tables.values()))


Job = BronzeJob | SilverJob | CdcTable | GoldJob


def parse_job(raw: Any) -> Job:
    if isinstance(raw, Mapping) and "inputs" in raw and raw.get("version") == 1:
        return GoldJob.parse(raw)
    source = raw.get("source") if isinstance(raw, Mapping) else None
    if not isinstance(source, Mapping) or raw.get("version") != 1:
        raise LineageError(
            "this is not a job of BRONZE_JOB_SPEC.md, SILVER_JOB_SPEC.md or GOLD_JOB_SPEC.md, version 1"
        )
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
