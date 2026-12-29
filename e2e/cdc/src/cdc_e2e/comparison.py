"""Compare a silver table with its source table, by key and by value."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from cdc_e2e.sources import SourceRows

Key = tuple[Any, ...]
MAX_EXAMPLES = 5


def silver_problem(
    source: SourceRows, silver: list[dict[str, Any]], left_out: frozenset[str] = frozenset()
) -> str | None:
    """Why silver is not a copy of the source without the columns ``left_out``, or None when it is one."""
    if not source.rows:
        return "the source has no rows, so nothing was tested"
    if not silver:
        return "silver has no rows"
    if unknown := left_out - set(source.columns):
        return f"the source has no columns {sorted(unknown)}, so leaving them out was not tested"
    if arrived := left_out & set(silver[0]):
        return f"silver has the columns {sorted(arrived)}, which should not leave the source"
    source = replace(source, columns=tuple(name for name in source.columns if name not in left_out))
    missing_columns = set(source.columns) - set(silver[0])
    if missing_columns:
        return f"silver has no columns {sorted(missing_columns)}"
    return _key_problem(source, silver) or _value_problem(source, silver)


def row_key(source: SourceRows, row: dict[str, Any]) -> Key:
    return tuple(comparable(row[column]) for column in source.key)


def comparable(value: Any, is_json: bool = False) -> Any:
    """The same value for a source type and for the Delta type the applier gives it."""
    if is_json and isinstance(value, str):
        return json.loads(value)
    if isinstance(value, dt.datetime):
        # MySQL DATETIME has no zone, the simulator writes UTC and silver stores UTC.
        return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def _key_problem(source: SourceRows, silver: list[dict[str, Any]]) -> str | None:
    expected = Counter(row_key(source, row) for row in source.rows)
    found = Counter(row_key(source, row) for row in silver)
    if expected == found:
        return None
    missing, unexpected = expected - found, found - expected
    return (
        f"expected {expected.total()} rows, found {found.total()}: "
        f"{missing.total()} missing {_examples(missing)}, "
        f"{unexpected.total()} unexpected or repeated {_examples(unexpected)}"
    )


def _value_problem(source: SourceRows, silver: list[dict[str, Any]]) -> str | None:
    silver_by_key = {row_key(source, row): row for row in silver}
    differences = [
        f"{row_key(source, row)} {column}: source {expected!r}, silver {found!r}"
        for row in source.rows
        for column, expected, found in _pairs(source, row, silver_by_key[row_key(source, row)])
        if expected != found
    ]
    if not differences:
        return None
    return f"{len(differences)} values differ: {'; '.join(differences[:MAX_EXAMPLES])}"


def _pairs(
    source: SourceRows, row: dict[str, Any], silver_row: dict[str, Any]
) -> Iterable[tuple[str, Any, Any]]:
    for column in source.columns:
        is_json = column in source.json_columns
        yield column, comparable(row[column], is_json), comparable(silver_row[column], is_json)


def _examples(keys: Counter[Key]) -> list[Key]:
    return list(keys)[:MAX_EXAMPLES]
