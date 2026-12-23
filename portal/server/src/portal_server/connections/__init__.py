"""What the portal asks its tools, one module per kind: this is where an answer meets our tables.

The tools themselves are in portal_server/connectors. Here is what they have in common: a step belongs to a
table, an alert to a pipeline. Some modules have no tool behind them (lineage, quality): only this platform
has these answers. known.py has the list.

- A connection only adds to the catalog. It never changes what the files of the repository say.
- A tool that cannot be read raises `AwayError`: its part of the page says so, and the rest goes on.
- Every request to a tool has a time limit shorter than LIMIT. LIMIT gives up on the answer, not on the
  thread that waits for it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Protocol

from fastapi import APIRouter

from portal_server.connectors import AwayError
from portal_server.words import title_of

__all__ = ["Additions", "AwayError", "Connection", "Json", "add_connections"]

log = logging.getLogger("portal_server")

Json = dict[str, Any]
LIMIT = 10.0
"""Seconds that one visit waits for the tools. They are asked at the same time."""


@dataclass
class Additions:
    """What a tool knows, in the names of `Table` and `Catalog` in portal/src/types.ts."""

    tables: dict[str, Json] = field(default_factory=dict)
    """Table id -> its new keys. `columns` is a dictionary, column name -> its new keys."""
    catalog: Json = field(default_factory=dict)


class Connection(Protocol):
    kind: str
    """One of `Kind` in portal/src/types.ts."""
    title: str
    """The name of the tool for a person, such as Airflow."""

    def read(self, tables: Sequence[Json]) -> Additions:
        """Called on each visit, with the tables of the repository. Do not change them.

        A connection with `after_others = True` gets them with what the other tools found. It is asked when
        those are done, so it must be quick.
        """

    def routes(self) -> APIRouter | None:
        """More questions that the page may ask, below /api/<kind>."""


def add_connections(content: Json, found: Sequence[Connection], limit: float = LIMIT) -> Json:
    """The catalog with everything that the tools know, which ones answered, and why the others did not."""
    files = {"kind": "files", "title": "The files of the platform", "state": "connected"}
    result = {**content, "tables": [dict(table) for table in content["tables"]], "connections": [files]}
    last = [connection for connection in found if getattr(connection, "after_others", False)]
    for some in ([connection for connection in found if connection not in last], last):
        _ask(result, some, limit)
    return result


def _ask(result: Json, found: Sequence[Connection], limit: float) -> None:
    pool = ThreadPoolExecutor(max_workers=max(len(found), 1), thread_name_prefix="connection")
    asked = [(connection, pool.submit(connection.read, result["tables"])) for connection in found]
    wait([answer for _, answer in asked], timeout=limit)
    pool.shutdown(wait=False, cancel_futures=True)
    tables = {table["id"]: dict(table) for table in result["tables"]}
    extra = Json()
    for connection, answer in asked:
        about = {"kind": connection.kind, "title": connection.title}
        why = ""
        if not answer.done():
            why = "It does not answer in time."
        elif isinstance(error := answer.exception(), AwayError):
            why = str(error)
        elif error:
            log.error("%s: unexpected answer", connection.title, exc_info=error)
            why = "Its answer cannot be understood. The log of the portal says why."
        else:
            _merge(tables, extra, answer.result())
        state = {"state": "away", "why": why} if why else {"state": "connected"}
        result["connections"].append({**about, **state})
    # What the files say wins, and a tool that is still working keeps the list that it was given.
    result["tables"] = list(tables.values())
    for key, value in extra.items():
        result.setdefault(key, value)


def _merge(tables: dict[str, Json], extra: Json, additions: Additions) -> None:
    extra.update(additions.catalog)
    for table_id, news in additions.tables.items():
        if table_id not in tables:
            continue
        table = tables[table_id]
        columns = _merge_columns(table["columns"], news.get("columns", {}))
        table.update({**news, "columns": columns})


def _merge_columns(columns: Sequence[Json], news: Mapping[str, Json]) -> list[Json]:
    known = {column["name"]: {**column, **news.get(column["name"], {})} for column in columns}
    for name, column in news.items():
        if name not in known:
            blank = {"name": name, "title": title_of(name), "type": "text", "meaning": "", "from": []}
            known[name] = {**blank, **column}
    return list(known.values())
