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
from decimal import Decimal
from typing import Any

from .errors import JobRuntimeError
from .plan import BINARY, BOOLEAN, DATE, DECIMAL, FLOAT, INTEGER, STRING, TIMESTAMP, Column, Plan
from .silver_types import (
    DECIMAL_PATTERN,
    DOUBLE_PATTERN,
    INT_PATTERN,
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


def literal(value: Any, silver_type: SilverType) -> str:
    """A typed SQL literal for a value already converted by ``convert_literal``."""
    kind = silver_type.kind
    if value is None:
        return f"CAST(NULL AS {sql_type(silver_type)})"
    if kind == "string":
        return lit(value)
    if kind in ("int", "bigint"):
        return f"CAST({int(value)} AS {sql_type(silver_type)})"
    if kind == "double":
        return f"CAST({lit(repr(float(value)))} AS DOUBLE)"
    if kind == "decimal":
        assert isinstance(value, Decimal)
        return f"CAST({lit(str(value))} AS {sql_type(silver_type)})"
    if kind == "boolean":
        return "TRUE" if value else "FALSE"
    if kind == "date":
        return f"DATE {lit(value.isoformat())}"
    if kind == "timestamp":
        utc = value.astimezone(_dt.timezone.utc).replace(tzinfo=None)
        return f"TIMESTAMP {lit(utc.isoformat(sep=' '))}"
    raise JobRuntimeError(f"no literal for {silver_type}")  # pragma: no cover


# ------------------------------------------------------------------- user SQL text

_VARCHAR = re.compile(r"\bVARCHAR\b(?!\s*\()", re.IGNORECASE)


def portable_sql(text: str) -> str:
    """Job SQL (the portable subset) as Spark SQL.

    Two differences of Spark's parser are bridged, outside the subset nothing changes:
    a backslash is an escape character in Spark string literals (in standard SQL, DuckDB
    and DataFusion it is an ordinary character), and Spark wants ``VARCHAR(n)`` where the
    subset writes ``VARCHAR``.
    """
    out: list[str] = []
    code_start = 0
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "'":
            i += 1
            continue
        out.append(_VARCHAR.sub("STRING", text[code_start:i]))
        j = i + 1
        while j < n:
            if text[j] == "'":
                if j + 1 < n and text[j + 1] == "'":
                    j += 2
                    continue
                break
            j += 1
        out.append(text[i : j + 1].replace("\\", "\\\\"))
        i = code_start = j + 1
    out.append(_VARCHAR.sub("STRING", text[code_start:]))
    return "".join(out)


# --------------------------------------------------------------------------- cleaning


def trim_ws(expr: str) -> str:
    return f"regexp_replace({expr}, {lit(TRIM_PATTERN)}, '')"


def clean(expr: str, name: str, plan: Plan, null_values) -> str:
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


# ------------------------------------------------------------------------------ casts


def cast(column: Column, expr: str) -> str:
    spec = column.cast
    assert spec is not None
    category = column.input.category
    kind = spec.type.kind
    target = sql_type(spec.type)
    if category == STRING:
        return _cast_string(spec, expr)
    if kind == "string":
        return canonical(category, expr, column.input.scale)
    if category == INTEGER:
        if kind in ("int", "bigint", "decimal"):
            return f"TRY_CAST({expr} AS {target})"
        if kind == "double":
            return f"CAST({expr} AS DOUBLE)"
        if kind == "boolean":
            return f"CASE WHEN {expr} = 1 THEN TRUE WHEN {expr} = 0 THEN FALSE END"
    if category in (FLOAT, DECIMAL):
        if kind in ("int", "bigint"):
            return f"CASE WHEN {expr} % 1 = 0 THEN TRY_CAST({expr} AS {target}) END"
        if kind == "double":
            return f"CAST({expr} AS DOUBLE)"
        if kind == "decimal":
            if category == FLOAT:
                return f"CASE WHEN {_finite(expr)} THEN TRY_CAST({expr} AS {target}) END"
            return f"TRY_CAST({expr} AS {target})"
    if category == BOOLEAN:
        if kind in ("int", "bigint"):
            return f"CASE WHEN {expr} THEN CAST(1 AS {target}) WHEN NOT {expr} THEN CAST(0 AS {target}) END"
        if kind == "double":
            return f"CASE WHEN {expr} THEN CAST(1 AS DOUBLE) WHEN NOT {expr} THEN CAST(0 AS DOUBLE) END"
        if kind == "boolean":
            return expr
    if category == DATE:
        if kind == "date":
            return expr
        if kind == "timestamp":
            return f"CAST({expr} AS TIMESTAMP)"
    if category == TIMESTAMP:
        if kind == "timestamp":
            return f"CAST({expr} AS TIMESTAMP)"
        if kind == "date":
            return f"CAST(CAST({expr} AS TIMESTAMP) AS DATE)"
    raise JobRuntimeError(f"cannot cast {column.input.detail} to {spec.type}")  # guarded by plan


def _numeric_text(spec: CastSpec, expr: str) -> str:
    out = trim_ws(expr)
    if spec.thousands_separator:
        out = f"replace({out}, {lit(spec.thousands_separator)}, '')"
    if spec.decimal_separator != ".":
        out = f"replace({out}, {lit(spec.decimal_separator)}, '.')"
    return out


def _cast_string(spec: CastSpec, expr: str) -> str:
    kind = spec.type.kind
    target = sql_type(spec.type)
    if kind == "string":
        return expr
    if kind in ("int", "bigint"):
        s = _numeric_text(spec, expr)
        return f"CASE WHEN ({s} RLIKE {lit(INT_PATTERN)}) THEN TRY_CAST({s} AS {target}) END"
    if kind == "double":
        s = _numeric_text(spec, expr)
        value = f"TRY_CAST({s} AS DOUBLE)"
        return f"CASE WHEN ({s} RLIKE {lit(DOUBLE_PATTERN)}) AND {_finite(value)} THEN {value} END"
    if kind == "decimal":
        s = _numeric_text(spec, expr)
        return f"CASE WHEN ({s} RLIKE {lit(DECIMAL_PATTERN)}) THEN TRY_CAST({s} AS {target}) END"
    if kind == "boolean":
        s = f"lower({trim_ws(expr)})"
        trues = ", ".join(lit(v) for v in spec.true_values)
        falses = ", ".join(lit(v) for v in spec.false_values)
        return f"CASE WHEN {s} IN ({trues}) THEN TRUE WHEN {s} IN ({falses}) THEN FALSE END"
    if kind in ("date", "timestamp"):
        assert spec.pattern is not None
        return parse_datetime(trim_ws(expr), spec.pattern, kind)
    raise JobRuntimeError(f"cannot cast string to {spec.type}")  # pragma: no cover


def parse_datetime(s: str, pattern: DatePattern, kind: str) -> str:
    """String -> DATE/TIMESTAMP with the spec's grammar (regex, then range checks)."""
    regex = lit(pattern.regex)

    def part(name: str, default: str) -> str:
        group = pattern.group(name)
        if group is None:
            return lit(default)
        return f"coalesce(nullif(regexp_extract({s}, {regex}, {group}), ''), {lit(default)})"

    year, month, day = part("Y", ""), part("m", "1"), part("d", "1")
    iso_date = f"lpad({year}, 4, '0') || '-' || lpad({month}, 2, '0') || '-' || lpad({day}, 2, '0')"
    matched = f"({s} RLIKE {regex} AND CAST({year} AS INT) >= 1)"
    if kind == "date":
        return f"CASE WHEN {matched} THEN TRY_CAST({iso_date} AS DATE) END"

    hour, minute, second = part("H", "0"), part("M", "0"), part("S", "0")
    fraction = part("f", "0")
    zone = part("z", "")
    iso = (
        f"{iso_date} || ' ' || lpad({hour}, 2, '0') || ':' || lpad({minute}, 2, '0') || ':' || "
        f"lpad({second}, 2, '0') || '.' || rpad(left({fraction}, 6), 6, '0')"
    )
    checks = f"{matched} AND CAST({hour} AS INT) <= 23 AND CAST({minute} AS INT) <= 59 AND CAST({second} AS INT) <= 59"
    if pattern.group("z") is None:
        return f"CASE WHEN {checks} THEN TRY_CAST({iso} AS TIMESTAMP) END"
    zone_hours = f"CAST(substr({zone}, 2, 2) AS INT)"
    zone_mins = f"(CASE WHEN length({zone}) > 3 THEN CAST(right({zone}, 2) AS INT) ELSE 0 END)"
    offset = (
        f"(CASE WHEN {zone} IN ('', 'Z') THEN 0 ELSE "
        f"(CASE WHEN left({zone}, 1) = '-' THEN -1 ELSE 1 END) * ({zone_hours} * 60 + {zone_mins}) END)"
    )
    zone_ok = f"({zone} IN ('', 'Z') OR ({zone_mins} <= 59 AND {zone_hours} * 60 + {zone_mins} <= 1080))"
    return f"CASE WHEN {checks} AND {zone_ok} THEN timestampadd(MINUTE, -({offset}), TRY_CAST({iso} AS TIMESTAMP)) END"


def _finite(expr: str) -> str:
    return f"(NOT isnan({expr}) AND {expr} NOT IN (double('inf'), double('-inf')))"


def passthrough(column: Column, expr: str) -> str:
    """An uncast column: timestamps (also TIMESTAMP_NTZ) become TIMESTAMP (UTC)."""
    if column.input.category == TIMESTAMP:
        return f"CAST({expr} AS TIMESTAMP)"
    return expr


# ------------------------------------------------------------------- canonical text


def canonical(category: str, expr: str, scale: int | None = None) -> str:
    """Canonical text of a value (SILVER_JOB_SPEC.md, "_record_hash"); NULL stays NULL."""
    if category == STRING:
        return expr
    if category == INTEGER:
        return f"CAST({expr} AS STRING)"
    if category == DECIMAL:
        # CAST(decimal AS STRING) switches to scientific notation below 1e-6 (``1E-7``);
        # format_number is exact (Java BigDecimal) and always plain, with the type's scale.
        return f"replace(format_number({expr}, {int(scale or 0)}), ',', '')"
    if category == BOOLEAN:
        return f"CASE WHEN {expr} THEN 'true' WHEN NOT {expr} THEN 'false' END"
    if category == DATE:
        return f"CAST({expr} AS STRING)"
    if category == TIMESTAMP:
        return f"date_format(CAST({expr} AS TIMESTAMP), {lit(TIMESTAMP_TEXT)})"
    if category == FLOAT:
        return canonical_double(f"CAST({expr} AS DOUBLE)")
    if category == BINARY:
        return f"lower(hex({expr}))"
    raise JobRuntimeError(f"no canonical text for {category}")


MIN_NORMAL = "2.2250738585072014e-308D"


def subnormal_sci(x: str) -> str:
    """``%.<p-1>e`` text of a subnormal double, correctly rounded, for the first p of 15/16/17 that round-trips.

    Java's ``%e`` pads the shortest ``Double.toString`` digits with zeros (``Double.MIN_VALUE`` ->
    ``4.90000000000000e-324``), which round-trips but is not the correctly rounded 15-digit text that
    DuckDB/Rust (C printf) produce (``4.94065645841247e-324``). Subnormals are rare, so they take the
    exact decimal expansion (``scala.math.BigDecimal.exact`` through ``reflect``) and round it in SQL.
    """
    exact = f"reflect('scala.math.BigDecimal', 'exact', abs({x}))"
    pattern = lit(r"^([0-9])\.?([0-9]*)E(-[0-9]+)$")
    lead = f"regexp_extract({exact}, {pattern}, 1)"
    digits = f"rpad(regexp_extract({exact}, {pattern}, 2), 18, '0')"
    exp = f"CAST(regexp_extract({exact}, {pattern}, 3) AS INT)"
    sign = f"CASE WHEN {x} < 0 THEN '-' ELSE '' END"

    def text(p: int) -> str:
        m = f"round(CAST({lead} || '.' || substr({digits}, 1, {p + 1}) AS DECIMAL(19,18)), {p - 1})"
        body = (
            f"CASE WHEN {m} >= 10 THEN '1e' || CAST({exp} + 1 AS STRING) ELSE CAST({m} AS STRING) || 'e' || {exp} END"
        )
        return f"({sign} || {body})"

    whens = " ".join(f"WHEN CAST({text(p)} AS DOUBLE) = {x} THEN {text(p)}" for p in (15, 16))
    return f"(CASE {whens} ELSE {text(17)} END)"


def canonical_double(x: str) -> str:
    """First of 15/16/17 significant digits that round-trips, normalised: 0.1 -> 1e-1, 150.0 -> 1.5e2."""
    candidates = " ".join(
        f"WHEN CAST(format_string('%.{p}e', {x}) AS DOUBLE) = {x} THEN format_string('%.{p}e', {x})" for p in (14, 15)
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


def record_hash(plan: Plan) -> str:
    parts = []
    for name in plan.hash_columns:
        scale = None
        if name not in ("_ingested_at", "_source"):
            silver_type = plan.column(name).silver_type
            scale = silver_type.scale if silver_type is not None else None
        text = canonical(category_of_kind(plan.kind_of(name)), ident(name), scale)
        parts.append(f"coalesce({text}, chr(30))")
    return f"sha2(concat_ws(chr(31), {', '.join(parts)}), 256)"


# ----------------------------------------------------------------------------- rules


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
        low, high = plan.rule_literals[rule.name]
        checks = []
        if low is not None:
            checks.append(f"{column} {'<' if rule.inclusive else '<='} {literal(low, silver_type)}")
        if high is not None:
            checks.append(f"{column} {'>' if rule.inclusive else '>='} {literal(high, silver_type)}")
        return f"coalesce(({' OR '.join(checks)}), FALSE)"
    if rule.type == "regex":
        return f"coalesce(NOT ({column} RLIKE {lit(rule.pattern or '')}), FALSE)"
    raise JobRuntimeError(f"rule type {rule.type} is evaluated elsewhere")  # pragma: no cover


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
        f"CASE WHEN {flag} THEN {ACTION_RANK[action]} ELSE 0 END" for flag, action in zip(flags, actions, strict=True)
    ]
    return f"greatest(0, {', '.join(terms)})" if terms else "0"


def reasons(flags: list[str], names: list[str], prefix: str | None = None) -> str:
    terms = [f"CASE WHEN {flag} THEN {lit(name)} END" for flag, name in zip(flags, names, strict=False)]
    if prefix is not None:
        terms.insert(0, f"nullif({prefix}, '')")
    return f"concat_ws('; ', {', '.join(terms)})" if terms else "''"
