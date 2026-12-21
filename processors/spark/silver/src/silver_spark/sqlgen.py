"""Spark SQL for every curation step of SILVER_JOB_SPEC.md.

Each function returns a SQL expression (text). Casts follow one pattern: the expression
yields the typed value, or NULL when the input cannot be converted; the pipeline flags a
cast failure as "input NOT NULL and output NULL". The string grammars are applied with
regular expressions so that every engine accepts exactly the same strings, instead of
relying on each engine's own (different) cast parser.
"""

from __future__ import annotations

import datetime as _dt
import re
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

TIMESTAMP_TEXT = "yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'"
ACTION_RANK = {"null": 0, "warn": 1, "drop": 2, "quarantine": 3, "fail": 4}


def ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def lit(text: str) -> str:
    """A Spark SQL string literal (backslash is an escape character in Spark literals)."""
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def sql_type(silver_type: SilverType) -> str:
    return {
        "string": "STRING",
        "int": "INT",
        "bigint": "BIGINT",
        "double": "DOUBLE",
        "boolean": "BOOLEAN",
        "date": "DATE",
        "timestamp": "TIMESTAMP",
    }.get(silver_type.kind) or f"DECIMAL({silver_type.precision},{silver_type.scale})"


def _timestamp_literal(value: _dt.datetime) -> str:
    utc = value.astimezone(_dt.UTC).replace(tzinfo=None)
    return f"TIMESTAMP {lit(utc.isoformat(sep=' '))}"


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


_VARCHAR = re.compile(r"\bVARCHAR\b(?!\s*\()", re.IGNORECASE)


def _string_literal_end(text: str, start: int) -> int:
    """Index of the quote closing the literal opened at ``start`` (``''`` is an escaped quote)."""
    position = start + 1
    while position < len(text):
        if text.startswith("''", position):
            position += 2
            continue
        if text[position] == "'":
            return position
        position += 1
    return position


def portable_sql(text: str) -> str:
    """Job SQL (the portable subset) as Spark SQL.

    Two differences of Spark's parser are bridged, outside the subset nothing changes:
    a backslash is an escape character in Spark string literals (in standard SQL, DuckDB
    and DataFusion it is an ordinary character), and Spark wants ``VARCHAR(n)`` where the
    subset writes ``VARCHAR``.
    """
    out: list[str] = []
    code_start = 0
    quote = text.find("'")
    while quote != -1:
        end = _string_literal_end(text, quote)
        out.append(_VARCHAR.sub("STRING", text[code_start:quote]))
        out.append(text[quote : end + 1].replace("\\", "\\\\"))
        code_start = end + 1
        quote = text.find("'", code_start)
    out.append(_VARCHAR.sub("STRING", text[code_start:]))
    return "".join(out)


def trim_ws(expr: str) -> str:
    return f"regexp_replace({expr}, {lit(TRIM_PATTERN)}, '')"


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


_NUMERIC_TO_INTEGER = "CASE WHEN {x} % 1 = 0 THEN TRY_CAST({x} AS {t}) END"
_BOOLEAN_TO_INTEGER = "CASE WHEN {x} THEN CAST(1 AS {t}) WHEN NOT {x} THEN CAST(0 AS {t}) END"
_FINITE = "(NOT isnan({x}) AND {x} NOT IN (double('inf'), double('-inf')))"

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
    (FLOAT, "decimal"): f"CASE WHEN {_FINITE} THEN TRY_CAST({{x}} AS {{t}}) END",
    (DECIMAL, "int"): _NUMERIC_TO_INTEGER,
    (DECIMAL, "bigint"): _NUMERIC_TO_INTEGER,
    (DECIMAL, "double"): "CAST({x} AS DOUBLE)",
    (DECIMAL, "decimal"): "TRY_CAST({x} AS {t})",
    (BOOLEAN, "int"): _BOOLEAN_TO_INTEGER,
    (BOOLEAN, "bigint"): _BOOLEAN_TO_INTEGER,
    (BOOLEAN, "double"): "CASE WHEN {x} THEN CAST(1 AS DOUBLE) WHEN NOT {x} THEN CAST(0 AS DOUBLE) END",
    (BOOLEAN, "boolean"): "{x}",
    (DATE, "date"): "{x}",
    (DATE, "timestamp"): "CAST({x} AS TIMESTAMP)",
    (TIMESTAMP, "timestamp"): "CAST({x} AS TIMESTAMP)",
    (TIMESTAMP, "date"): "CAST(CAST({x} AS TIMESTAMP) AS DATE)",
}


def cast(column: Column, expr: str) -> str:
    spec = column.cast
    assert spec is not None
    category = column.input.category
    kind = spec.type.kind
    if category == STRING:
        return _cast_string(spec, expr)
    if kind == "string":
        return canonical(category, expr, column.input.scale)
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
        finite = _FINITE.format(x=value)
        return f"CASE WHEN ({text} RLIKE {lit(DOUBLE_PATTERN)}) AND {finite} THEN {value} END"
    pattern = DECIMAL_PATTERN if kind == "decimal" else INT_PATTERN
    return f"CASE WHEN ({text} RLIKE {lit(pattern)}) THEN TRY_CAST({text} AS {sql_type(spec.type)}) END"


def _cast_string_to_boolean(spec: CastSpec, expr: str) -> str:
    lowered = f"lower({trim_ws(expr)})"
    trues = ", ".join(lit(v) for v in spec.true_values)
    falses = ", ".join(lit(v) for v in spec.false_values)
    return f"CASE WHEN {lowered} IN ({trues}) THEN TRUE WHEN {lowered} IN ({falses}) THEN FALSE END"


class DateTimeParseSql:
    """String -> DATE/TIMESTAMP with the spec's grammar (regex, then range checks)."""

    def __init__(self, text: str, pattern: DatePattern):
        self.text = text
        self.pattern = pattern
        self.regex = lit(pattern.regex)

    def part(self, name: str, default: str) -> str:
        group = self.pattern.group(name)
        if group is None:
            return lit(default)
        return f"coalesce(nullif(regexp_extract({self.text}, {self.regex}, {group}), ''), {lit(default)})"

    def _iso_date(self) -> str:
        year, month, day = self.part("Y", ""), self.part("m", "1"), self.part("d", "1")
        return f"lpad({year}, 4, '0') || '-' || lpad({month}, 2, '0') || '-' || lpad({day}, 2, '0')"

    def _matched(self) -> str:
        return f"({self.text} RLIKE {self.regex} AND CAST({self.part('Y', '')} AS INT) >= 1)"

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
            f"{self._matched()} AND CAST({hour} AS INT) <= {MAX_HOUR} "
            f"AND CAST({minute} AS INT) <= {MAX_MINUTE} AND CAST({second} AS INT) <= {MAX_SECOND}"
        )
        if self.pattern.group("z") is None:
            return f"CASE WHEN {checks} THEN TRY_CAST({iso} AS TIMESTAMP) END"
        offset, zone_ok = self._zone_offset()
        return (
            f"CASE WHEN {checks} AND {zone_ok} THEN "
            f"timestampadd(MINUTE, -({offset}), TRY_CAST({iso} AS TIMESTAMP)) END"
        )

    def _zone_offset(self) -> tuple[str, str]:
        """(offset in minutes, validity check) of the captured zone."""
        zone = self.part("z", "")
        hours = f"CAST(substr({zone}, 2, 2) AS INT)"
        minutes = f"(CASE WHEN length({zone}) > 3 THEN CAST(right({zone}, 2) AS INT) ELSE 0 END)"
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
    """An uncast column: timestamps (also TIMESTAMP_NTZ) become TIMESTAMP (UTC)."""
    if column.input.category == TIMESTAMP:
        return f"CAST({expr} AS TIMESTAMP)"
    return expr


_CANONICAL_TEMPLATES = {
    STRING: "{x}",
    INTEGER: "CAST({x} AS STRING)",
    DATE: "CAST({x} AS STRING)",
    BOOLEAN: "CASE WHEN {x} THEN 'true' WHEN NOT {x} THEN 'false' END",
    TIMESTAMP: f"date_format(CAST({{x}} AS TIMESTAMP), {lit(TIMESTAMP_TEXT)})",
    BINARY: "lower(hex({x}))",
}


def canonical(category: str, expr: str, scale: int | None = None) -> str:
    """Canonical text of a value (SILVER_JOB_SPEC.md, "_record_hash"); NULL stays NULL."""
    if category == DECIMAL:
        # CAST(decimal AS STRING) switches to scientific notation below 1e-6 (``1E-7``);
        # format_number is exact (Java BigDecimal) and always plain, with the type's scale.
        return f"replace(format_number({expr}, {int(scale or 0)}), ',', '')"
    if category == FLOAT:
        return canonical_double(f"CAST({expr} AS DOUBLE)")
    template = _CANONICAL_TEMPLATES.get(category)
    if template is None:
        raise JobRuntimeError(f"no canonical text for {category}")
    return template.format(x=expr)


MIN_NORMAL = "2.2250738585072014e-308D"


class SubnormalText:
    """``%.<p-1>e`` text of a subnormal double, correctly rounded, for the first p of 15/16/17 that
    round-trips.

    Java's ``%e`` pads the shortest ``Double.toString`` digits with zeros (``Double.MIN_VALUE`` ->
    ``4.90000000000000e-324``), which round-trips but is not the correctly rounded 15-digit text that
    DuckDB/Rust (C printf) produce (``4.94065645841247e-324``). Subnormals are rare, so they take the
    exact decimal expansion (``scala.math.BigDecimal.exact`` through ``reflect``) and round it in SQL.
    """

    def __init__(self, x: str):
        self.x = x
        exact = f"reflect('scala.math.BigDecimal', 'exact', abs({x}))"
        pattern = lit(r"^([0-9])\.?([0-9]*)E(-[0-9]+)$")
        self.lead = f"regexp_extract({exact}, {pattern}, 1)"
        self.digits = f"rpad(regexp_extract({exact}, {pattern}, 2), 18, '0')"
        self.exponent = f"CAST(regexp_extract({exact}, {pattern}, 3) AS INT)"
        self.sign = f"CASE WHEN {x} < 0 THEN '-' ELSE '' END"

    def with_digits(self, digits: int) -> str:
        mantissa = (
            f"round(CAST({self.lead} || '.' || substr({self.digits}, 1, {digits + 1}) AS DECIMAL(19,18)), "
            f"{digits - 1})"
        )
        body = (
            f"CASE WHEN {mantissa} >= 10 THEN '1e' || CAST({self.exponent} + 1 AS STRING) "
            f"ELSE CAST({mantissa} AS STRING) || 'e' || {self.exponent} END"
        )
        return f"({self.sign} || {body})"

    def sql(self) -> str:
        whens = " ".join(
            f"WHEN CAST({self.with_digits(p)} AS DOUBLE) = {self.x} THEN {self.with_digits(p)}"
            for p in (15, 16)
        )
        return f"(CASE {whens} ELSE {self.with_digits(17)} END)"


def subnormal_sci(x: str) -> str:
    return SubnormalText(x).sql()


def canonical_double(x: str) -> str:
    """First of 15/16/17 significant digits that round-trips, normalised: 0.1 -> 1e-1, 150.0 -> 1.5e2."""
    candidates = " ".join(
        f"WHEN CAST(format_string('%.{p}e', {x}) AS DOUBLE) = {x} THEN format_string('%.{p}e', {x})"
        for p in (14, 15)
    )
    sci = f"(CASE WHEN abs({x}) < {MIN_NORMAL} THEN {subnormal_sci(x)} ELSE (CASE {candidates} "
    sci += f"ELSE format_string('%.16e', {x}) END) END)"
    pattern = lit(r"^(-?[0-9])\.?([0-9]*)e([+-][0-9]+)$")
    lead = f"regexp_extract({sci}, {pattern}, 1)"
    frac = f"regexp_replace(regexp_extract({sci}, {pattern}, 2), '0+$', '')"
    exp = f"CAST(CAST(regexp_extract({sci}, {pattern}, 3) AS INT) AS STRING)"
    normal = f"{lead} || CASE WHEN {frac} = '' THEN '' ELSE '.' || {frac} END || 'e' || {exp}"
    return (
        f"CASE WHEN {x} IS NULL THEN NULL WHEN isnan({x}) THEN 'NaN' "
        f"WHEN {x} = double('inf') THEN 'Infinity' WHEN {x} = double('-inf') THEN '-Infinity' "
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


def _hash_scale(name: str, plan: Plan) -> int | None:
    if name in ("_ingested_at", "_source"):
        return None
    silver_type = plan.column(name).silver_type
    return silver_type.scale if silver_type is not None else None


def record_hash(plan: Plan) -> str:
    parts = [
        f"coalesce({canonical(category_of_kind(plan.kind_of(n)), ident(n), _hash_scale(n, plan))}, chr(30))"
        for n in plan.hash_columns
    ]
    return f"sha2(concat_ws(chr(31), {', '.join(parts)}), 256)"


def violation(rule: Rule, plan: Plan) -> str:
    """Boolean SQL: TRUE when the row violates ``rule`` (never NULL)."""
    if rule.type == "not_null":
        return f"({ident(rule.column)} IS NULL)"
    if rule.type == "expression":
        return f"coalesce(NOT ({portable_sql(rule.expression or '')}), FALSE)"
    column = ident(rule.column)
    silver_type = _rule_type(rule.column, plan)
    if rule.type == "accepted_values":
        values = ", ".join(literal(v, silver_type) for v in plan.rule_literals[rule.name])
        return f"coalesce({column} NOT IN ({values}), FALSE)"
    if rule.type == "range":
        return _range_violation(rule, column, silver_type, plan.rule_literals[rule.name])
    if rule.type == "regex":
        return f"coalesce(NOT ({column} RLIKE {lit(rule.pattern or '')}), FALSE)"
    raise JobRuntimeError(f"rule type {rule.type} is evaluated elsewhere")  # pragma: no cover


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
