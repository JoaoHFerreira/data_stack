"""The numbers of analytics/metrics as something to ask: which ones may run, and what a result is made of.

The formula becomes SQL, so it runs only when `analytics/tools/check_metrics.py` finds nothing wrong with its
file. That program is asked (checks.py), so its rules are written once.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from portal_server import checks
from portal_server.connections import Json
from portal_server.numbers import METRICS
from portal_server.pipelines import ReadError, read_yaml

DIALECT = "trino"
AMOUNT = "amount"
NOT_CHECKED = "it cannot be checked now. The log of the portal says why"
# The engine rounds a division of decimals.
CLOSE = {"rel_tol": 1e-9, "abs_tol": 1e-4}


@dataclass(frozen=True)
class SharedNumber:
    name: str
    title: str
    unit: str
    formula: str
    split_by: tuple[str, ...]
    columns: tuple[str, ...]
    """What it is made of: the columns that the formula adds up."""


def read_shared(root: Path, table: Json) -> tuple[list[SharedNumber], list[Json]]:
    """The numbers of this table that may be asked, and why the others may not."""
    shown = table.get("numbers", [])
    if not shown:
        return [], []
    mistakes = checks.metric_mistakes(root)
    found, refused = [], []
    for number in shown:
        file = number["file"].removeprefix(f"{METRICS.as_posix()}/")
        if mistakes is None:
            refused.append({"title": number["title"], "why": NOT_CHECKED})
        elif file in mistakes:
            refused.append({"title": number["title"], "why": f"its file has a mistake: {mistakes[file][0]}"})
        else:
            found.append(_shared(root, number))
    return found, refused


def _shared(root: Path, number: Json) -> SharedNumber:
    formula = read_yaml(root / number["file"], number["file"])["formula"]
    if not isinstance(formula, str):
        raise ReadError(f"{number['file']}: formula is not a text")
    used = [column.name for column in sqlglot.parse_one(formula, read=DIALECT).find_all(exp.Column)]
    return SharedNumber(
        number["name"],
        number["title"],
        number["unit"],
        formula,
        tuple(number["splitBy"]),
        tuple(dict.fromkeys(used)),
    )


def agrees(number: SharedNumber, sums: Mapping[str, Any], value: Any) -> bool:
    """Do the sums that a person sees give the number that the engine gave?"""
    expected = _value(sqlglot.parse_one(number.formula, read=DIALECT), sums)
    if expected is None or value is None:
        return expected is value
    return math.isclose(expected, float(value), **CLOSE)


def _value(node: Any, sums: Mapping[str, Any]) -> float | None:
    """The formula, calculated here. Only for one that check_metrics.py accepts: it has no other parts."""
    if isinstance(node, exp.Column):
        return None if sums[node.name] is None else float(sums[node.name])
    if isinstance(node, exp.Literal):
        return float(node.this)
    if isinstance(node, (exp.Sum, exp.Paren, exp.Cast)):
        return _value(node.this, sums)
    left, right = _value(node.this, sums), _value(node.expression, sums)
    if isinstance(node, exp.Nullif):
        return None if left == right else left
    return None if left is None or right is None else _calculated(node, left, right)


def _calculated(node: Any, left: float, right: float) -> float:
    if isinstance(node, exp.Add):
        return left + right
    if isinstance(node, exp.Sub):
        return left - right
    if isinstance(node, exp.Div):
        return left / right
    raise ReadError(f"{type(node).__name__} is not a part of a shared number")


def names(numbers: Sequence[SharedNumber]) -> dict[str, SharedNumber]:
    return {number.name: number for number in numbers}
