"""DuckDB SQL for every curation step of SILVER_JOB_SPEC.md.

Each function returns a SQL expression (text). Casts follow one pattern: the expression
yields the typed value, or NULL when the input cannot be converted; the pipeline flags a
cast failure as "input NOT NULL and output NULL". The string grammars are applied with
regular expressions so that every engine accepts exactly the same strings, instead of
relying on each engine's own (different) cast parser.
"""

from __future__ import annotations

import datetime as _dt
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from .errors import JobRuntimeError
from .plan import BINARY, BOOLEAN, DATE, DECIMAL, FLOAT, INTEGER, STRING, TIMESTAMP, Column, Plan
from .silver_types import (
    DECIMAL_PATTERN,
    DOUBLE_PATTERN,
    INT_PATTERN,
    MAX_HOUR,
    MAX_MINUTE,
    MAX_SECOND,
    MAX_ZONE_OFFSET_MINUTES,
    TRIM_PATTERN,
    DatePattern,
    SilverType,
)
from .spec import CastSpec, Rule

ACTION_RANK = {"null": 0, "warn": 1, "drop": 2, "quarantine": 3, "fail": 4}


def ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def sql_type(silver_type: SilverType) -> str:
    return {
        "string": "VARCHAR",
        "int": "INTEGER",
        "bigint": "BIGINT",
        "double": "DOUBLE",
        "boolean": "BOOLEAN",
        "date": "DATE",
        "timestamp": "TIMESTAMPTZ",
    }.get(silver_type.kind) or f"DECIMAL({silver_type.precision},{silver_type.scale})"


def _timestamp_literal(value: _dt.datetime) -> str:
    utc = value.astimezone(_dt.UTC).replace(tzinfo=None)
    return f"CAST(TIMESTAMP {lit(utc.isoformat(sep=' '))} AS TIMESTAMPTZ)"


def _decimal_literal(value: Decimal, sql: str) -> str:
    assert isinstance(value, Decimal)
    return f"CAST({lit(str(value))} AS {sql})"


_LITERALS: dict[str, Callable[[Any, str], str]] = {
    "string": lambda value, _sql: lit(value),
    "int": lambda value, sql: f"CAST({int(value)} AS {sql})",
    "bigint": lambda value, sql: f"CAST({int(value)} AS {sql})",
    "double": lambda value, _sql: f"CAST({lit(repr(float(value)))} AS DOUBLE)",
    "decimal": _decimal_literal,
    "boolean": lambda value, _sql: "TRUE" if value else "FALSE",
    "date": lambda value, _sql: f"DATE {lit(value.isoformat())}",
    "timestamp": lambda value, _sql: _timestamp_literal(value),
}


def literal(value: Any, silver_type: SilverType) -> str:
    """A typed SQL literal for a value already converted by ``convert_literal``."""
    if value is None:
        return f"CAST(NULL AS {sql_type(silver_type)})"
    return _LITERALS[silver_type.kind](value, sql_type(silver_type))


def trim_ws(expr: str) -> str:
    return f"regexp_replace({expr}, {lit(TRIM_PATTERN)}, '', 'g')"


def clean(expr: str, name: str, plan: Plan, null_values: tuple[str, ...]) -> str:
    """trim -> null_values -> empty_to_null -> lowercase/uppercase."""
    out = expr
    if name in plan.trim:
        out = trim_ws(out)
    if name in plan.nullify and null_values:
        values = ", ".join(lit(v) for v in null_values)
        out = f"CASE WHEN {out} IN ({values}) THEN NULL ELSE {out} END"
    if name in plan.empty_to_null:
        out = f"NULLIF({out}, '')"
    if name in plan.lowercase:
        out = f"lower({out})"
    if name in plan.uppercase:
        out = f"upper({out})"
    return out


_NUMERIC_TO_INTEGER = "CASE WHEN {x} = trunc({x}) THEN TRY_CAST({x} AS {t}) END"
_BOOLEAN_TO_INTEGER = "CASE WHEN {x} THEN CAST(1 AS {t}) WHEN NOT {x} THEN CAST(0 AS {t}) END"

# (input category, target kind) -> template over {x} (the expression) and {t} (the SQL type).
# Pairs missing here are refused by plan.SUPPORTED_CASTS before any SQL is built.
_CAST_TEMPLATES = {
    (INTEGER, "int"): "TRY_CAST({x} AS {t})",
    (INTEGER, "bigint"): "TRY_CAST({x} AS {t})",
    (INTEGER, "decimal"): "TRY_CAST({x} AS {t})",
    (INTEGER, "double"): "CAST({x} AS DOUBLE)",
    (INTEGER, "boolean"): "CASE WHEN {x} = 1 THEN TRUE WHEN {x} = 0 THEN FALSE END",
    (FLOAT, "int"): _NUMERIC_TO_INTEGER,
    (FLOAT, "bigint"): _NUMERIC_TO_INTEGER,
    (FLOAT, "double"): "CAST({x} AS DOUBLE)",
    (FLOAT, "decimal"): "CASE WHEN isfinite({x}) THEN TRY_CAST({x} AS {t}) END",
    (DECIMAL, "int"): _NUMERIC_TO_INTEGER,
    (DECIMAL, "bigint"): _NUMERIC_TO_INTEGER,
    (DECIMAL, "double"): "CAST({x} AS DOUBLE)",
    (DECIMAL, "decimal"): "TRY_CAST({x} AS {t})",
    (BOOLEAN, "int"): _BOOLEAN_TO_INTEGER,
    (BOOLEAN, "bigint"): _BOOLEAN_TO_INTEGER,
    (BOOLEAN, "double"): "CASE WHEN {x} THEN 1.0::DOUBLE WHEN NOT {x} THEN 0.0::DOUBLE END",
    (BOOLEAN, "boolean"): "{x}",
    (DATE, "date"): "{x}",
    (DATE, "timestamp"): "CAST(CAST({x} AS TIMESTAMP) AS TIMESTAMPTZ)",
    (TIMESTAMP, "timestamp"): "CAST({x} AS TIMESTAMPTZ)",
    (TIMESTAMP, "date"): "CAST(CAST({x} AS TIMESTAMPTZ) AS DATE)",
}


def cast(column: Column, expr: str) -> str:
    spec = column.cast
    assert spec is not None
    category = column.input.category
    kind = spec.type.kind
    if category == STRING:
        return _cast_string(spec, expr)
    if kind == "string":
        return canonical(category, expr)
    template = _CAST_TEMPLATES.get((category, kind))
    if template is None:
        raise JobRuntimeError(f"cannot cast {column.input.detail} to {spec.type}")
    return template.format(x=expr, t=sql_type(spec.type))


def _numeric_text(spec: CastSpec, expr: str) -> str:
    out = trim_ws(expr)
    if spec.thousands_separator:
        out = f"replace({out}, {lit(spec.thousands_separator)}, '')"
    if spec.decimal_separator != ".":
        out = f"replace({out}, {lit(spec.decimal_separator)}, '.')"
    return out


def _cast_string(spec: CastSpec, expr: str) -> str:
    kind = spec.type.kind
    if kind == "string":
        return expr
    if kind == "boolean":
        return _cast_string_to_boolean(spec, expr)
    if kind in ("date", "timestamp"):
        assert spec.pattern is not None
        return parse_datetime(trim_ws(expr), spec.pattern, kind)
    text = _numeric_text(spec, expr)
    if kind == "double":
        value = f"TRY_CAST({text} AS DOUBLE)"
        grammar = f"regexp_full_match({text}, {lit(DOUBLE_PATTERN)})"
        return f"CASE WHEN {grammar} AND isfinite({value}) THEN {value} END"
    pattern = DECIMAL_PATTERN if kind == "decimal" else INT_PATTERN
    grammar = f"regexp_full_match({text}, {lit(pattern)})"
    return f"CASE WHEN {grammar} THEN TRY_CAST({text} AS {sql_type(spec.type)}) END"


def _cast_string_to_boolean(spec: CastSpec, expr: str) -> str:
    lowered = f"lower({trim_ws(expr)})"
    trues = ", ".join(lit(v) for v in spec.true_values)
    falses = ", ".join(lit(v) for v in spec.false_values)
    return f"CASE WHEN {lowered} IN ({trues}) THEN TRUE WHEN {lowered} IN ({falses}) THEN FALSE END"


# DuckDB struct field names are case-insensitive, so %m and %M need distinct names.
_PART_NAMES = {
    "Y": "year",
    "m": "month",
    "d": "day",
    "H": "hour",
    "M": "minute",
    "S": "second",
    "f": "fraction",
    "z": "zone",
}


class DateTimeParseSql:
    """String -> DATE/TIMESTAMPTZ with the spec's grammar (regex, then range checks)."""

    def __init__(self, text: str, pattern: DatePattern):
        self.pattern = pattern
        captured = sorted(((p, g) for p, g in pattern.groups if g is not None), key=lambda item: item[1])
        fields = ", ".join(lit(_PART_NAMES[part]) for part, _ in captured)
        self.struct = f"regexp_extract({text}, {lit(pattern.regex)}, [{fields}])"

    def part(self, name: str, default: str) -> str:
        if self.pattern.group(name) is None:
            return lit(default)
        return f"coalesce(nullif({self.struct}.{ident(_PART_NAMES[name])}, ''), {lit(default)})"

    def _iso_date(self) -> str:
        year, month, day = self.part("Y", ""), self.part("m", "1"), self.part("d", "1")
        return f"lpad({year}, 4, '0') || '-' || lpad({month}, 2, '0') || '-' || lpad({day}, 2, '0')"

    def _matched(self) -> str:
        return f"({self.struct}.{ident('year')} <> '' AND CAST({self.part('Y', '')} AS INTEGER) >= 1)"

    def to_date(self) -> str:
        return f"CASE WHEN {self._matched()} THEN TRY_CAST({self._iso_date()} AS DATE) END"

    def to_timestamp(self) -> str:
        hour, minute, second = self.part("H", "0"), self.part("M", "0"), self.part("S", "0")
        fraction = self.part("f", "0")
        iso = (
            f"{self._iso_date()} || ' ' || lpad({hour}, 2, '0') || ':' || lpad({minute}, 2, '0') || ':' || "
            f"lpad({second}, 2, '0') || '.' || rpad(left({fraction}, 6), 6, '0')"
        )
        checks = (
            f"{self._matched()} AND CAST({hour} AS INTEGER) <= {MAX_HOUR} "
            f"AND CAST({minute} AS INTEGER) <= {MAX_MINUTE} AND CAST({second} AS INTEGER) <= {MAX_SECOND}"
        )
        if self.pattern.group("z") is None:
            return f"CASE WHEN {checks} THEN CAST(TRY_CAST({iso} AS TIMESTAMP) AS TIMESTAMPTZ) END"
        offset, zone_ok = self._zone_offset()
        return (
            f"CASE WHEN {checks} AND {zone_ok} THEN "
            f"CAST(TRY_CAST({iso} AS TIMESTAMP) - to_minutes(CAST({offset} AS BIGINT)) AS TIMESTAMPTZ) END"
        )

    def _zone_offset(self) -> tuple[str, str]:
        """(offset in minutes, validity check) of the captured zone."""
        zone = self.part("z", "")
        hours = f"CAST(substr({zone}, 2, 2) AS INTEGER)"
        minutes = f"(CASE WHEN length({zone}) > 3 THEN CAST(right({zone}, 2) AS INTEGER) ELSE 0 END)"
        sign = f"(CASE WHEN left({zone}, 1) = '-' THEN -1 ELSE 1 END)"
        offset = f"(CASE WHEN {zone} IN ('', 'Z') THEN 0 ELSE {sign} * ({hours} * 60 + {minutes}) END)"
        zone_ok = (
            f"({zone} IN ('', 'Z') OR ({minutes} <= {MAX_MINUTE} "
            f"AND {hours} * 60 + {minutes} <= {MAX_ZONE_OFFSET_MINUTES}))"
        )
        return offset, zone_ok


def parse_datetime(text: str, pattern: DatePattern, kind: str) -> str:
    parser = DateTimeParseSql(text, pattern)
    return parser.to_date() if kind == "date" else parser.to_timestamp()


def passthrough(column: Column, expr: str) -> str:
    """An uncast column: timestamps become TIMESTAMPTZ (UTC), the rest is unchanged."""
    if column.input.category == TIMESTAMP:
        return f"CAST({expr} AS TIMESTAMPTZ)"
    return expr


_CANONICAL_TEMPLATES = {
    STRING: "{x}",
    INTEGER: "CAST({x} AS VARCHAR)",
    DECIMAL: "CAST({x} AS VARCHAR)",
    DATE: "CAST({x} AS VARCHAR)",
    BOOLEAN: "CASE WHEN {x} THEN 'true' WHEN NOT {x} THEN 'false' END",
    TIMESTAMP: "strftime(CAST({x} AS TIMESTAMPTZ), '%Y-%m-%dT%H:%M:%S.%fZ')",
    BINARY: "lower(hex({x}))",
}


def canonical(category: str, expr: str) -> str:
    """Canonical text of a value (SILVER_JOB_SPEC.md, "_record_hash"); NULL stays NULL."""
    if category == FLOAT:
        return canonical_double(f"CAST({expr} AS DOUBLE)")
    template = _CANONICAL_TEMPLATES.get(category)
    if template is None:
        raise JobRuntimeError(f"no canonical text for {category}")
    return template.format(x=expr)


def canonical_double(x: str) -> str:
    """Shortest round-trip digits, normalised: 0.1 -> 1e-1, 150.0 -> 1.5e2."""
    candidates = " ".join(
        f"WHEN CAST(printf('%.{p}e', {x}) AS DOUBLE) = {x} THEN printf('%.{p}e', {x})" for p in (14, 15)
    )
    sci = f"(CASE {candidates} ELSE printf('%.16e', {x}) END)"
    pattern = lit(r"^(-?[0-9])\.?([0-9]*)e([+-][0-9]+)$")
    lead = f"regexp_extract({sci}, {pattern}, 1)"
    frac = f"rtrim(regexp_extract({sci}, {pattern}, 2), '0')"
    exp = f"CAST(CAST(regexp_extract({sci}, {pattern}, 3) AS INTEGER) AS VARCHAR)"
    normal = f"{lead} || CASE WHEN {frac} = '' THEN '' ELSE '.' || {frac} END || 'e' || {exp}"
    return (
        f"CASE WHEN {x} IS NULL THEN NULL WHEN isnan({x}) THEN 'NaN' "
        f"WHEN isinf({x}) AND {x} > 0 THEN 'Infinity' WHEN isinf({x}) THEN '-Infinity' "
        f"WHEN {x} = 0 THEN '0e0' ELSE {normal} END"
    )


def category_of_kind(kind: str) -> str:
    """Category of an *output* column kind, for canonical text."""
    return {
        "string": STRING,
        "int": INTEGER,
        "bigint": INTEGER,
        "integer": INTEGER,
        "double": FLOAT,
        "decimal": DECIMAL,
        "boolean": BOOLEAN,
        "date": DATE,
        "timestamp": TIMESTAMP,
        "binary": BINARY,
    }.get(kind, kind)


def record_hash(plan: Plan) -> str:
    parts = [
        f"coalesce({canonical(category_of_kind(plan.kind_of(name)), ident(name))}, chr(30))"
        for name in plan.hash_columns
    ]
    return f"sha256(concat_ws(chr(31), {', '.join(parts)}))"


def violation(rule: Rule, plan: Plan) -> str:
    """Boolean SQL: TRUE when the row violates ``rule`` (never NULL)."""
    if rule.type == "not_null":
        return f"({ident(rule.column)} IS NULL)"
    if rule.type == "expression":
        return f"coalesce(NOT ({rule.expression}), FALSE)"
    column = ident(rule.column)
    if rule.type == "regex":
        return f"coalesce(NOT regexp_matches({column}, {lit(rule.pattern or '')}), FALSE)"
    silver_type = _rule_type(rule.column, plan)
    if rule.type == "accepted_values":
        values = ", ".join(literal(v, silver_type) for v in plan.rule_literals[rule.name])
        return f"coalesce({column} NOT IN ({values}), FALSE)"
    return _range_violation(rule, column, silver_type, plan.rule_literals[rule.name])


def _range_violation(rule: Rule, column: str, silver_type: SilverType, bounds: tuple[Any, Any]) -> str:
    low, high = bounds
    checks = []
    if low is not None:
        checks.append(f"{column} {'<' if rule.inclusive else '<='} {literal(low, silver_type)}")
    if high is not None:
        checks.append(f"{column} {'>' if rule.inclusive else '>='} {literal(high, silver_type)}")
    return f"coalesce(({' OR '.join(checks)}), FALSE)"


def _rule_type(name: str, plan: Plan) -> SilverType:
    if name == "_ingested_at":
        return SilverType("timestamp")
    if name == "_source":
        return SilverType("string")
    silver_type = plan.column(name).silver_type
    assert silver_type is not None
    return silver_type


def unique_violation(rule: Rule) -> str:
    cols = ", ".join(ident(c) for c in rule.columns)
    not_null = " AND ".join(f"{ident(c)} IS NOT NULL" for c in rule.columns)
    return f"(count(*) OVER (PARTITION BY {cols}) > 1 AND {not_null})"


def order_terms(columns: list[str], keep: str) -> list[str]:
    direction = "DESC NULLS LAST" if keep == "latest" else "ASC NULLS FIRST"
    return [f"{ident(c)} {direction}" for c in columns]


def severity(flags: list[str], actions: list[str]) -> str:
    terms = [
        f"CASE WHEN {flag} THEN {ACTION_RANK[action]} ELSE 0 END"
        for flag, action in zip(flags, actions, strict=True)
    ]
    return f"greatest(0, {', '.join(terms)})" if terms else "0"


def reasons(flags: list[str], names: list[str], prefix: str | None = None) -> str:
    terms = [f"CASE WHEN {flag} THEN {lit(name)} END" for flag, name in zip(flags, names, strict=False)]
    if prefix is not None:
        terms.insert(0, f"nullif({prefix}, '')")
    return f"concat_ws('; ', {', '.join(terms)})" if terms else "''"
