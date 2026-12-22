"""Columns used by a predicate of the silver spec: ``where``, ``filters``, ``expression`` rules.

The engines parse this text with three different SQL parsers. Only what means the same on all of
them is answered; anything else is unresolved (SILVER_JOB_SPEC.md, "portable SQL subset").
"""

from __future__ import annotations

import re
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from stack_lineage.errors import UnresolvedError

_PORTABLE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")

# Words that some SQL parsers read as a function call when they are written without parentheses.
_FUNCTION_WORDS = frozenset(
    {"current_user", "session_user", "system_user", "user", "current_role", "current_schema"}
    | {"current_catalog", "localtime", "localtimestamp", "current_date", "current_time", "current_timestamp"}
    | {"utc_date", "utc_time", "utc_timestamp", "rowid", "today", "now"}
)

_OUTSIDE_SUBSET: tuple[tuple[Any, str], ...] = (
    (exp.Query, "a subquery"),
    (exp.Subquery, "a subquery"),
    (exp.Lambda, "a lambda"),
    (exp.Dot, "a nested field"),
    (exp.Bracket, "a nested field"),
    (exp.Star, "a *"),
    (exp.Placeholder, "a parameter"),
    (exp.Parameter, "a parameter"),
    (exp.SessionParameter, "a parameter"),
    (exp.Window, "a window function"),
)


def columns_of(text: str, known: frozenset[str] | None) -> tuple[str, ...]:
    """The column names in ``text``, in order. ``known`` is every column it may use, if known."""
    expression = _parse(text)
    _refuse_outside_subset(expression, text)
    names = [_column_name(column, known) for column in expression.find_all(exp.Column, bfs=False)]
    return tuple(dict.fromkeys(names))


def _parse(text: str) -> exp.Expression:
    if "{{" in text or "{%" in text:
        raise UnresolvedError(f"`{text}` holds a template that is not rendered")
    try:
        statements = sqlglot.parse(f"SELECT 1 WHERE ({text})", read="duckdb")
    except SqlglotError:
        raise UnresolvedError(f"`{text}` cannot be parsed") from None
    if len(statements) != 1 or statements[0] is None:
        raise UnresolvedError(f"`{text}` is not one expression")
    where = statements[0].args.get("where")
    # Text such as "a) OR (b" closes the parenthesis added above: the rest is then outside of it.
    if (
        where is None
        or not isinstance(where.this, exp.Paren)
        or set(_used_clauses(statements[0])) != {"where"}
    ):
        raise UnresolvedError(f"`{text}` is not one expression")
    inner: exp.Expression = where.this.this
    return inner


def _used_clauses(statement: exp.Expr) -> list[str]:
    return [name for name, value in statement.args.items() if value and name != "expressions"]


def _refuse_outside_subset(expression: exp.Expression, text: str) -> None:
    for kind, label in _OUTSIDE_SUBSET:
        if expression.find(kind):
            raise UnresolvedError(f"`{text}` uses {label}, outside the portable SQL subset")
    unknown_call = expression.find(exp.Anonymous)
    if unknown_call:
        raise UnresolvedError(f"`{text}` calls {unknown_call.name}, outside the portable SQL subset")


def _column_name(column: exp.Column, known: frozenset[str] | None) -> str:
    identifier = column.this
    name: str = column.name
    if column.table or not isinstance(identifier, exp.Identifier) or identifier.quoted:
        raise UnresolvedError(f"`{column.sql()}` is not a plain column name")
    if known is not None:
        if name not in known:
            raise UnresolvedError(f"`{name}` is not a column of the dataset")
        return name
    if name in _FUNCTION_WORDS or not _PORTABLE_NAME.match(name):
        raise UnresolvedError(f"`{name}` may not be a column: its meaning depends on the engine")
    return name
