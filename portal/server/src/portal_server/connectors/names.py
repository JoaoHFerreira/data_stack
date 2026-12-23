"""What the databases (`oltp`) have in common: one row per column, put together to tables."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from itertools import groupby
from typing import Any

from portal_server.connectors import ShownAs, SourceColumn, SourceTable

Row = tuple[Any, ...]
"""Table, its comment, column, type, its comment, whether it is in the key. Ordered by table."""


def tables(rows: Iterable[Row], shown_as: Callable[[str], ShownAs]) -> list[SourceTable]:
    return [_table(list(found), shown_as) for _, found in groupby(rows, key=lambda row: row[0])]


def _table(rows: list[Row], shown_as: Callable[[str], ShownAs]) -> SourceTable:
    columns = [
        SourceColumn(name=name, stored=stored, shown=shown_as(stored), comment=comment or "", key=bool(key))
        for _, _, name, stored, comment, key in rows
    ]
    return SourceTable(name=rows[0][0], comment=rows[0][1] or "", columns=tuple(columns))


def first_word(stored: str) -> str:
    """`numeric` of `numeric(18,2)`, `timestamp` of `timestamp with time zone`."""
    return re.split(r"\W", stored.lower(), maxsplit=1)[0]
