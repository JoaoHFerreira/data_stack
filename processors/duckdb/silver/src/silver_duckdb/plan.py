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

    def source_of(self, name: str) -> str | None:
        """The bronze column an output column comes from; None for the ones the job adds."""
        if name in (PROCESSED_AT, RECORD_HASH):
            return None
        return name if name in self.lineage else self.column(name).source

    def output_names(self, job: Job) -> list[str]:
        names = self.business_names + (self.lineage if self.keep_lineage else [])
        if job.audit.processed_at:
            names.append(PROCESSED_AT)
        if job.audit.record_hash:
            names.append(RECORD_HASH)
        return names


_DEFAULT_OUTPUT_TYPES = {
    STRING: ("string", SilverType("string")),
    INTEGER: ("integer", SilverType("bigint")),
    FLOAT: ("double", SilverType("double")),
    BOOLEAN: (BOOLEAN, SilverType(BOOLEAN)),
    DATE: (DATE, SilverType(DATE)),
    TIMESTAMP: (TIMESTAMP, SilverType(TIMESTAMP)),
}


def output_kind(column: InputColumn, cast: CastSpec | None) -> tuple[str, SilverType | None]:
    if cast is not None:
        return cast.type.kind, cast.type
    if column.category == DECIMAL:
        return "decimal", SilverType("decimal", column.precision, column.scale)
    return _DEFAULT_OUTPUT_TYPES.get(column.category, (column.category, None))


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


class PlanBuilder:
    """Resolves one job against the bronze columns, step by step in the spec's order."""

    def __init__(self, job: Job, inputs: Sequence[InputColumn]):
        self.job = job
        self.transform = job.transform
        self.inputs = list(inputs)
        self.by_name = {c.name: c for c in inputs}
        self.silver_names: list[str] = []

    def build(self) -> Plan:
        self._refuse_hidden_columns()
        named = self._rename(self._business_inputs())
        self.silver_names = [name for name, _ in named]
        plan = Plan(
            columns=self._typed_columns(named),
            lineage=[n for n in LINEAGE if n in self.by_name],
            keep_lineage=self.job.audit.keep_lineage,
        )
        self._resolve_cleaning(plan)
        self._resolve_defaults(plan)
        self._check_flow_columns(plan)
        self._resolve_record_hash(plan)
        self._check_target(plan)
        return plan

    def _refuse_hidden_columns(self) -> None:
        hidden = [c.name for c in self.inputs if c.name.startswith(HIDDEN_PREFIX)]
        if hidden:
            raise JobRuntimeError(f"bronze column {hidden[0]!r} uses the reserved prefix {HIDDEN_PREFIX}")

    def _require_bronze(self, names: Sequence[str], where: str) -> None:
        missing = [n for n in names if n not in self.by_name]
        if missing:
            raise JobRuntimeError(
                f"{where}: column(s) {', '.join(missing)} not found in bronze; available: "
                f"{', '.join(c.name for c in self.inputs)}"
            )

    def _require_silver(self, names: Sequence[str], where: str) -> None:
        missing = [n for n in names if n not in self.silver_names]
        if missing:
            raise JobRuntimeError(
                f"{where}: column(s) {', '.join(missing)} not found; "
                f"silver columns are: {', '.join(self.silver_names)}"
            )

    def _business_inputs(self) -> list[InputColumn]:
        selected = [c for c in self.inputs if c.name not in LINEAGE]
        if self.transform.select is not None:
            self._require_bronze(self.transform.select, "transform.select")
            selected = [self.by_name[n] for n in self.transform.select]
        if self.transform.exclude:
            self._require_bronze(self.transform.exclude, "transform.exclude")
            selected = [c for c in selected if c.name not in self.transform.exclude]
        return selected

    def _rename(self, business_inputs: list[InputColumn]) -> list[tuple[str, InputColumn]]:
        rename = dict(self.transform.rename)
        self._require_bronze(list(rename), "transform.rename")
        kept = {c.name for c in business_inputs}
        dropped = [n for n in rename if n not in kept]
        if dropped:
            raise JobRuntimeError(f"transform.rename: column(s) {', '.join(dropped)} are not selected")
        named = [(self._silver_name(column, rename), column) for column in business_inputs]
        self._refuse_name_clashes(named)
        return named

    def _silver_name(self, column: InputColumn, rename: dict[str, str]) -> str:
        if column.name in rename:
            return rename[column.name]
        if not self.transform.snake_case or column.name.startswith("_"):
            return column.name
        converted = snake_case(column.name)
        if not converted:
            raise JobRuntimeError(f"transform.snake_case: column {column.name!r} has no usable characters")
        return converted

    @staticmethod
    def _refuse_name_clashes(named: list[tuple[str, InputColumn]]) -> None:
        seen: dict[str, str] = {}
        for new, column in named:
            if new in seen:
                raise JobRuntimeError(f"columns {seen[new]!r} and {column.name!r} both become {new!r}")
            if new in AUDIT_COLUMNS or new.startswith(HIDDEN_PREFIX):
                raise JobRuntimeError(f"column {column.name!r} becomes the reserved name {new!r}")
            seen[new] = column.name

    def _typed_columns(self, named: list[tuple[str, InputColumn]]) -> list[Column]:
        casts = {spec.column: spec for spec in self.transform.cast}
        self._require_silver(list(casts), "transform.cast")
        columns = []
        for new, column in named:
            spec = casts.get(new)
            if spec is not None:
                _check_cast(new, column, spec)
            kind, silver_type = output_kind(column, spec)
            columns.append(Column(new, column.name, column, spec, kind, silver_type))
        return columns

    def _resolve_cleaning(self, plan: Plan) -> None:
        string_inputs = [c.name for c in plan.columns if c.is_string_input]

        def scope(value: Any, where: str) -> list[str]:
            if value is True:
                return list(string_inputs)
            if not value:
                return []
            self._require_silver(value, where)
            non_strings = [n for n in value if n not in string_inputs]
            if non_strings:
                raise JobRuntimeError(
                    f"{where}: column(s) {', '.join(non_strings)} are not strings in bronze"
                )
            return list(value)

        plan.trim = scope(self.transform.trim, "transform.trim")
        plan.empty_to_null = scope(self.transform.empty_to_null, "transform.empty_to_null")
        plan.nullify = list(string_inputs) if self.transform.null_values else []
        plan.lowercase = scope(list(self.transform.lowercase), "transform.lowercase")
        plan.uppercase = scope(list(self.transform.uppercase), "transform.uppercase")

    def _resolve_defaults(self, plan: Plan) -> None:
        for name, value in self.transform.defaults:
            self._require_silver([name], "transform.defaults")
            plan.defaults[name] = _literal(value, plan.column(name), f"transform.defaults.{name}")

    def _check_flow_columns(self, plan: Plan) -> None:
        flow = plan.flow_names
        if self.job.deduplicate is not None:
            _require_flow(self.job.deduplicate.keys, flow, "deduplicate.keys")
            _require_flow(self.job.deduplicate.order_by, flow, "deduplicate.order_by")
        for rule in self.job.quality.rules:
            _check_rule(rule, plan, flow)

    def _resolve_record_hash(self, plan: Plan) -> None:
        if not self.job.audit.record_hash:
            return
        hashed = list(self.job.audit.record_hash_columns or plan.business_names)
        self._require_silver(hashed, "audit.record_hash_columns")
        unhashable = [name for name in hashed if plan.column(name).kind == OTHER]
        if unhashable:
            name = unhashable[0]
            raise JobRuntimeError(
                f"audit.record_hash: column {name} has type {plan.column(name).input.detail}, "
                "which cannot be hashed"
            )
        plan.hash_columns = hashed

    def _check_target(self, plan: Plan) -> None:
        target = self.job.target
        output = plan.output_names(self.job)
        for name in target.partition_by:
            _check_partition_column(name, plan, output)
        if len(target.partition_by) == len(output):
            raise JobRuntimeError("target.partition_by uses every column; nothing would be left in the files")
        if target.mode == "merge":
            _require_flow(target.merge_keys or (), output, "target.merge_keys")
            order = self.job.deduplicate.order_by if self.job.deduplicate else ("_ingested_at",)
            _require_flow(order, output, "merge ordering (deduplicate.order_by)")


def build_plan(job: Job, inputs: Sequence[InputColumn]) -> Plan:
    return PlanBuilder(job, inputs).build()


def _check_cast(name: str, column: InputColumn, spec: CastSpec) -> None:
    if spec.type.kind not in SUPPORTED_CASTS[column.category]:
        detail = column.detail or column.category
        hint = (
            " (cast it to decimal(p,s) instead)"
            if column.category == FLOAT and spec.type.kind == "string"
            else ""
        )
        raise JobRuntimeError(f"transform.cast.{name}: cannot cast {detail} to {spec.type}{hint}")
    if column.category == STRING:
        return
    if spec.decimal_separator != "." or spec.thousands_separator:
        raise JobRuntimeError(
            f"transform.cast.{name}: separators need a string column, {name} is {column.category}"
        )
    if spec.format:
        raise JobRuntimeError(
            f"transform.cast.{name}: format needs a string column, {name} is {column.category}"
        )


def _check_partition_column(name: str, plan: Plan, output: Sequence[str]) -> None:
    if name not in output:
        raise JobRuntimeError(
            f"target.partition_by: column {name} is not in the output ({', '.join(output)})"
        )
    if plan.kind_of(name) not in PARTITION_KINDS:
        raise JobRuntimeError(
            f"target.partition_by: column {name} is {plan.kind_of(name)}; "
            "partition by string, int, bigint, date or boolean"
        )


def _require_flow(names: Sequence[str], flow: Sequence[str], where: str) -> None:
    missing = [n for n in names if n not in flow]
    if missing:
        raise JobRuntimeError(
            f"{where}: column(s) {', '.join(missing)} not found; columns are: {', '.join(flow)}"
        )


def _literal(value: Any, column: Column, where: str) -> Any:
    if column.silver_type is None:
        raise JobRuntimeError(
            f"{where}: column {column.name} has type {column.input.detail}; no literal possible"
        )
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
    if rule.type == "regex":
        if plan.kind_of(name) != "string":
            raise JobRuntimeError(
                f"{where}: regex rules need a string column, {name} is {plan.kind_of(name)}"
            )
        return
    silver_type = _rule_column_type(name, plan)
    if silver_type is None:
        raise JobRuntimeError(f"{where}: column {name} has an unsupported type for this rule")
    try:
        plan.rule_literals[rule.name] = _rule_literals(rule, silver_type)
    except LiteralError as exc:
        raise JobRuntimeError(f"{where}: {exc} (column {name} is {silver_type})") from None


def _rule_column_type(name: str, plan: Plan) -> SilverType | None:
    if name in LINEAGE:
        return SilverType(plan.kind_of(name))
    return plan.column(name).silver_type


def _rule_literals(rule: Rule, silver_type: SilverType) -> Any:
    if rule.type == "accepted_values":
        return [convert_literal(v, silver_type) for v in rule.values]
    return (
        None if rule.min is None else convert_literal(rule.min, silver_type),
        None if rule.max is None else convert_literal(rule.max, silver_type),
    )
