"""What the SQL of a gold table proves about its numbers.

A number may be added up over the rows of the table only when each source row is in exactly one of them:
`orders` per day gives `orders` per month, but an average or a 95% limit does not. This follows the SQL from
the result back to its `sum` and `count`. What it cannot follow is not proved, and is not offered.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope

Parts = tuple[tuple[int, str], ...]
"""How a number is made of others in the same row: ((1, "gross"), (-1, "refund"))."""


@dataclass(frozen=True)
class Step:
    """An expression, the SELECT it is in, and the names of the tables on the way to it."""

    scope: Scope
    expression: exp.Expr
    way: tuple[str, ...] = ()


def read_totals(sql: str, keys: Sequence[str]) -> dict[str, Parts]:
    """The columns that may be added up, and what each is made of (nothing: the table does not say)."""
    try:
        root = build_scope(sqlglot.parse_one(sql, dialect="duckdb"))
    except SqlglotError:
        return {}
    if root is None or not isinstance(root.expression, exp.Select):
        return {}
    return _GoldSelect(root, keys).totals()


class _GoldSelect:
    def __init__(self, root: Scope, keys: Sequence[str]) -> None:
        self._columns = {item.alias_or_name: item.unalias() for item in root.expression.expressions}
        self._root = root
        self._keys = [list(_origins(Step(root, self._columns[key]))) for key in keys if key in self._columns]
        self._has_keys = bool(keys) and len(self._keys) == len(keys)

    def totals(self) -> dict[str, Parts]:
        if not self._has_keys:
            return {}
        found = {name: item for name, item in self._columns.items() if self._adds_up(Step(self._root, item))}
        plain = {_without_cast(item).sql(): name for name, item in found.items()}
        return {name: _parts(item, plain) for name, item in found.items()}

    def _adds_up(self, step: Step) -> bool:
        item = step.expression
        match item:
            case exp.Paren() | exp.Cast() | exp.Neg():
                return self._adds_up(_inside(step, item.this))
            case exp.Add() | exp.Sub():
                return self._adds_up(_inside(step, item.left)) and self._adds_up(_inside(step, item.right))
            case exp.Coalesce():
                return all(map(_is_zero, item.expressions)) and self._adds_up(_inside(step, item.this))
            case exp.Column():
                before = _follow(step)
                return before is not None and self._adds_up(before)
            case exp.Filter():
                return self._is_total(step, item.this)
        return self._is_total(step, item)

    def _is_total(self, step: Step, item: exp.Expr) -> bool:
        if not isinstance(item, exp.Sum | exp.Count) or isinstance(item.this, exp.Distinct):
            return False
        return all(self._decides(step, origins) for origins in self._keys)

    @staticmethod
    def _decides(step: Step, origins: list[Step]) -> bool:
        """The key is one of the groups of this sum. Else one group could be in several rows of the table."""
        return any(
            origin.scope is step.scope and origin.way == step.way and not origin.expression.find(exp.AggFunc)
            for origin in origins
        )


def _inside(step: Step, expression: exp.Expr) -> Step:
    return Step(step.scope, expression, step.way)


def _origins(step: Step | None) -> Iterator[Step]:
    while step is not None:
        yield step
        step = _follow(step) if isinstance(step.expression, exp.Column) else None


def _follow(step: Step) -> Step | None:
    """The expression behind a column, one SELECT earlier. None: it comes from a table, or it is not clear."""
    column, names = step.expression, list(step.scope.selected_sources)
    name = column.text("table") or (names[0] if len(names) == 1 else "")
    source = step.scope.sources.get(name)
    if not isinstance(source, Scope) or not isinstance(source.expression, exp.Select):
        return None
    for item in source.expression.expressions:
        if item.alias_or_name == column.name:
            return Step(source, item.unalias(), (*step.way, name))
    return None


def _is_zero(item: exp.Expr) -> bool:
    return isinstance(item, exp.Literal) and not item.is_string and float(item.this) == 0


def _without_cast(item: exp.Expr) -> exp.Expr:
    return _without_cast(item.this) if isinstance(item, exp.Cast | exp.Paren) else item


def _parts(item: exp.Expr, plain: dict[str, str]) -> Parts:
    terms = list(_terms(item, 1))
    names = [plain.get(term.sql()) for _, term in terms]
    if len(terms) == 1 or None in names:
        return ()
    return tuple((sign, name) for (sign, _), name in zip(terms, names, strict=True) if name)


def _terms(item: exp.Expr, sign: int) -> Iterator[tuple[int, exp.Expr]]:
    item = _without_cast(item)
    match item:
        case exp.Add() | exp.Sub():
            yield from _terms(item.left, sign)
            yield from _terms(item.right, -sign if isinstance(item, exp.Sub) else sign)
        case exp.Neg():
            yield from _terms(item.this, -sign)
        case _:
            yield sign, item
