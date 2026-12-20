"""Resolve a job against the bronze schema: which columns, with which names and types.

Engine-neutral: the engine describes the bronze columns as ``InputColumn`` (name and a
type *category*), and gets back a ``Plan`` the engine turns into SQL or DataFrame code.
Every schema-dependent check of the spec happens here and raises ``JobRuntimeError``
(exit 1), before any data is processed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .errors import JobRuntimeError
from .naming import snake_case
from .silver_types import LiteralError, SilverType, convert_literal
from .spec import AUDIT_COLUMNS, LINEAGE, PROCESSED_AT, RECORD_HASH, CastSpec, Job, Rule

# Categories of input types.
STRING, INTEGER, FLOAT, DECIMAL, BOOLEAN, DATE, TIMESTAMP, BINARY, OTHER = (
    "string",
    "integer",
    "float",
    "decimal",
    "boolean",
    "date",
    "timestamp",
    "binary",
    "other",
)
PARTITION_KINDS = ("string", "int", "bigint", "integer", "date", "boolean")
HIDDEN_PREFIX = "__s_"


@dataclass(frozen=True)
class InputColumn:
    name: str
    category: str
    precision: int | None = None
    scale: int | None = None
    detail: str = ""  # the engine's own type name, for messages


@dataclass(frozen=True)
class Column:
    """A business column of the output."""

    name: str  # silver name
    source: str  # bronze name
    input: InputColumn
    cast: CastSpec | None
    kind: str  # silver kind after the cast step (see ``output_kind``)
    silver_type: SilverType | None  # None for binary/other columns

    @property
    def is_string_input(self) -> bool:
        return self.input.category == STRING


@dataclass
class Plan:
    columns: list[Column]
    lineage: list[str]  # lineage columns present in bronze (kept in the flow)
    keep_lineage: bool
    trim: list[str] = field(default_factory=list)
    nullify: list[str] = field(default_factory=list)  # null_values apply here
    empty_to_null: list[str] = field(default_factory=list)
    lowercase: list[str] = field(default_factory=list)
    uppercase: list[str] = field(default_factory=list)
    defaults: dict[str, Any] = field(default_factory=dict)  # column -> converted python value
    rule_literals: dict[str, Any] = field(default_factory=dict)  # rule name -> converted values
    hash_columns: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ helpers

    def column(self, name: str) -> Column:
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(name)

    @property
    def business_names(self) -> list[str]:
        return [c.name for c in self.columns]

    @property
    def flow_names(self) -> list[str]:
        """Columns that travel through the pipeline: business + lineage present."""
        return self.business_names + self.lineage

    @property
    def cast_columns(self) -> list[Column]:
        return [c for c in self.columns if c.cast is not None]

    def kind_of(self, name: str) -> str:
        if name == "_ingested_at":
            return "timestamp"
        if name == "_source":
            return "string"
        return self.column(name).kind

    def output_names(self, job: Job) -> list[str]:
        names = self.business_names + (self.lineage if self.keep_lineage else [])
        if job.audit.processed_at:
            names.append(PROCESSED_AT)
        if job.audit.record_hash:
            names.append(RECORD_HASH)
        return names


def output_kind(column: InputColumn, cast: CastSpec | None) -> tuple[str, SilverType | None]:
    if cast is not None:
        return cast.type.kind, cast.type
    category = column.category
    if category == STRING:
        return "string", SilverType("string")
    if category == INTEGER:
        return "integer", SilverType("bigint")
    if category == FLOAT:
        return "double", SilverType("double")
    if category == DECIMAL:
        return "decimal", SilverType("decimal", column.precision, column.scale)
    if category in (BOOLEAN, DATE, TIMESTAMP):
        return category, SilverType(category)
    return category, None  # binary / other


# Which (input category -> target kind) casts exist; anything else is "not supported".
SUPPORTED_CASTS = {
    STRING: {"string", "int", "bigint", "double", "decimal", "boolean", "date", "timestamp"},
    INTEGER: {"string", "int", "bigint", "double", "decimal", "boolean"},
    FLOAT: {"int", "bigint", "double", "decimal"},
    DECIMAL: {"string", "int", "bigint", "double", "decimal"},
    BOOLEAN: {"string", "int", "bigint", "double", "boolean"},
    DATE: {"string", "date", "timestamp"},
    TIMESTAMP: {"string", "date", "timestamp"},
    BINARY: set(),
    OTHER: set(),
}


def build_plan(job: Job, inputs: Sequence[InputColumn]) -> Plan:
    by_name = {c.name: c for c in inputs}
    t = job.transform
    for column in inputs:
        if column.name.startswith(HIDDEN_PREFIX):
            raise JobRuntimeError(f"bronze column {column.name!r} uses the reserved prefix {HIDDEN_PREFIX}")

    def require(names: Sequence[str], where: str) -> None:
        missing = [n for n in names if n not in by_name]
        if missing:
            raise JobRuntimeError(
                f"{where}: column(s) {', '.join(missing)} not found in bronze; available: "
                f"{', '.join(c.name for c in inputs)}"
            )

    # ------------------------------------------------------ select / exclude / rename
    business_inputs = [c for c in inputs if c.name not in LINEAGE]
    if t.select is not None:
        require(t.select, "transform.select")
        business_inputs = [by_name[n] for n in t.select]
    if t.exclude:
        require(t.exclude, "transform.exclude")
        business_inputs = [c for c in business_inputs if c.name not in t.exclude]
    rename = dict(t.rename)
    require(list(rename), "transform.rename")
    kept = {c.name for c in business_inputs}
    dropped = [n for n in rename if n not in kept]
    if dropped:
        raise JobRuntimeError(f"transform.rename: column(s) {', '.join(dropped)} are not selected")

    names: list[tuple[str, InputColumn]] = []
    for column in business_inputs:
        if column.name in rename:
            new = rename[column.name]
        elif t.snake_case and not column.name.startswith("_"):
            new = snake_case(column.name)
            if not new:
                raise JobRuntimeError(f"transform.snake_case: column {column.name!r} has no usable characters")
        else:
            new = column.name
        names.append((new, column))
    seen: dict[str, str] = {}
    for new, column in names:
        if new in seen:
            raise JobRuntimeError(f"columns {seen[new]!r} and {column.name!r} both become {new!r}")
        if new in AUDIT_COLUMNS or new.startswith(HIDDEN_PREFIX):
            raise JobRuntimeError(f"column {column.name!r} becomes the reserved name {new!r}")
        seen[new] = column.name

    silver_names = [n for n, _ in names]

    def require_silver(cols: Sequence[str], where: str) -> None:
        missing = [n for n in cols if n not in silver_names]
        if missing:
            raise JobRuntimeError(
                f"{where}: column(s) {', '.join(missing)} not found; silver columns are: {', '.join(silver_names)}"
            )

    # ---------------------------------------------------------------------- casts
    casts = {spec.column: spec for spec in t.cast}
    require_silver(list(casts), "transform.cast")
    columns: list[Column] = []
    for new, column in names:
        spec = casts.get(new)
        if spec is not None and spec.type.kind not in SUPPORTED_CASTS[column.category]:
            detail = column.detail or column.category
            hint = (
                " (cast it to decimal(p,s) instead)" if column.category == FLOAT and spec.type.kind == "string" else ""
            )
            raise JobRuntimeError(f"transform.cast.{new}: cannot cast {detail} to {spec.type}{hint}")
        if (
            spec is not None
            and (spec.decimal_separator != "." or spec.thousands_separator)
            and column.category != STRING
        ):
            raise JobRuntimeError(f"transform.cast.{new}: separators need a string column, {new} is {column.category}")
        if spec is not None and spec.format and column.category != STRING:
            raise JobRuntimeError(f"transform.cast.{new}: format needs a string column, {new} is {column.category}")
        kind, silver_type = output_kind(column, spec)
        columns.append(Column(new, column.name, column, spec, kind, silver_type))

    lineage = [n for n in LINEAGE if n in by_name]
    plan = Plan(columns=columns, lineage=lineage, keep_lineage=job.audit.keep_lineage)
    string_inputs = [c.name for c in columns if c.is_string_input]

    # ------------------------------------------------------------------- cleaning
    def scope(value: Any, where: str) -> list[str]:
        if value is True:
            return list(string_inputs)
        if not value:
            return []
        require_silver(value, where)
        bad = [n for n in value if n not in string_inputs]
        if bad:
            raise JobRuntimeError(f"{where}: column(s) {', '.join(bad)} are not strings in bronze")
        return list(value)

    plan.trim = scope(t.trim, "transform.trim")
    plan.empty_to_null = scope(t.empty_to_null, "transform.empty_to_null")
    plan.nullify = list(string_inputs) if t.null_values else []
    plan.lowercase = scope(list(t.lowercase), "transform.lowercase")
    plan.uppercase = scope(list(t.uppercase), "transform.uppercase")

    # ------------------------------------------------------------------- defaults
    for name, value in t.defaults:
        require_silver([name], "transform.defaults")
        plan.defaults[name] = _literal(value, plan.column(name), f"transform.defaults.{name}")

    # ------------------------------------------------------------------ dedup etc.
    flow = plan.flow_names
    if job.deduplicate is not None:
        _require_flow(job.deduplicate.keys, flow, "deduplicate.keys")
        _require_flow(job.deduplicate.order_by, flow, "deduplicate.order_by")
    for rule in job.quality.rules:
        _check_rule(rule, plan, flow)
    if job.audit.record_hash:
        hashed = list(job.audit.record_hash_columns or plan.business_names)
        require_silver(hashed, "audit.record_hash_columns")
        for name in hashed:
            if plan.column(name).kind == OTHER:
                raise JobRuntimeError(
                    f"audit.record_hash: column {name} has type {plan.column(name).input.detail}, "
                    "which cannot be hashed"
                )
        plan.hash_columns = hashed
    output = plan.output_names(job)
    for name in job.target.partition_by:
        if name not in output:
            raise JobRuntimeError(f"target.partition_by: column {name} is not in the output ({', '.join(output)})")
        if plan.kind_of(name) not in PARTITION_KINDS:
            raise JobRuntimeError(
                f"target.partition_by: column {name} is {plan.kind_of(name)}; "
                "partition by string, int, bigint, date or boolean"
            )
    if len(job.target.partition_by) == len(output):
        raise JobRuntimeError("target.partition_by uses every column; nothing would be left in the files")
    if job.target.mode == "merge":
        _require_flow(job.target.merge_keys or (), output, "target.merge_keys")
        order = job.deduplicate.order_by if job.deduplicate else ("_ingested_at",)
        _require_flow(order, output, "merge ordering (deduplicate.order_by)")
    return plan


def _require_flow(names: Sequence[str], flow: Sequence[str], where: str) -> None:
    missing = [n for n in names if n not in flow]
    if missing:
        raise JobRuntimeError(f"{where}: column(s) {', '.join(missing)} not found; columns are: {', '.join(flow)}")


def _literal(value: Any, column: Column, where: str) -> Any:
    if column.silver_type is None:
        raise JobRuntimeError(f"{where}: column {column.name} has type {column.input.detail}; no literal possible")
    try:
        return convert_literal(value, column.silver_type)
    except LiteralError as exc:
        raise JobRuntimeError(f"{where}: {exc} (column {column.name} is {column.silver_type})") from None


def _check_rule(rule: Rule, plan: Plan, flow: Sequence[str]) -> None:
    where = f"quality rule {rule.name}"
    if rule.type == "expression":
        return
    _require_flow(rule.columns, flow, where)
    if rule.type in ("not_null", "unique"):
        return
    name = rule.column
    silver_type: SilverType | None
    if name in ("_ingested_at", "_source"):
        silver_type = SilverType(plan.kind_of(name))
    else:
        silver_type = plan.column(name).silver_type
    if rule.type == "regex":
        if plan.kind_of(name) != "string":
            raise JobRuntimeError(f"{where}: regex rules need a string column, {name} is {plan.kind_of(name)}")
        return
    if silver_type is None:
        raise JobRuntimeError(f"{where}: column {name} has an unsupported type for this rule")
    try:
        if rule.type == "accepted_values":
            plan.rule_literals[rule.name] = [convert_literal(v, silver_type) for v in rule.values]
        else:  # range
            plan.rule_literals[rule.name] = (
                None if rule.min is None else convert_literal(rule.min, silver_type),
                None if rule.max is None else convert_literal(rule.max, silver_type),
            )
    except LiteralError as exc:
        raise JobRuntimeError(f"{where}: {exc} (column {name} is {silver_type})") from None
