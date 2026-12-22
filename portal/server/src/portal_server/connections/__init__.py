"""The tools that the portal reads, one module each. docs/detailed-todo/portal-connections.md has the order.

A module has a class with the shape of `Connection`, and a function `connect(settings, repository)` that
returns None when nobody has given the address of the tool. To add one: write it, and put it in KNOWN of
known.py.

- A tool only adds to the catalog. It never changes what the files of the repository say.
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

from portal_server.words import title_of

log = logging.getLogger("portal_server")

Json = dict[str, Any]
LIMIT = 10.0
"""Seconds that one visit waits for the tools. They are asked at the same time."""


class AwayError(Exception):
    """The tool cannot be read now. The message is for a person, without an address or a password."""


@dataclass
class Additions:
    """What a tool knows, in the names of `Table` and `Catalog` in portal/src/types.ts."""

    tables: dict[str, Json] = field(default_factory=dict)
    """Table id -> its new keys. `columns` is a dictionary, column name -> its new keys."""
    catalog: Json = field(default_factory=dict)


class Connection(Protocol):
    name: str
    """One of `Part` in portal/src/types.ts."""

    def read(self, tables: Sequence[Json]) -> Additions:
        """Called on each visit, with the tables of the repository. Do not change them.

        A connection with `after_others = True` gets them with what the other tools found. It is asked when
        those are done, so it must be quick.
        """

    def routes(self) -> APIRouter | None:
        """More questions that the page may ask, below /api/<name>."""


def add_connections(content: Json, found: Sequence[Connection], limit: float = LIMIT) -> Json:
    """The catalog with everything that the tools know, which ones answered, and why the others did not."""
    result = {**content, "tables": [dict(table) for table in content["tables"]], "connected": ["files"]}
    result["away"] = {}
    last = [connection for connection in found if getattr(connection, "after_others", False)]
    for some in ([connection for connection in found if connection not in last], last):
        _ask(result, some, limit)
    return result


def _ask(result: Json, found: Sequence[Connection], limit: float) -> None:
    pool = ThreadPoolExecutor(max_workers=max(len(found), 1), thread_name_prefix="connection")
    asked = [(connection.name, pool.submit(connection.read, result["tables"])) for connection in found]
    wait([answer for _, answer in asked], timeout=limit)
    pool.shutdown(wait=False, cancel_futures=True)
    tables = {table["id"]: dict(table) for table in result["tables"]}
    away, extra = result["away"], Json()
    for name, answer in asked:
        if not answer.done():
            away[name] = "It does not answer in time."
        elif isinstance(error := answer.exception(), AwayError):
            away[name] = str(error)
        elif error:
            log.error("%s: unexpected answer", name, exc_info=error)
            away[name] = "Its answer cannot be understood. The log of the portal says why."
        else:
            result["connected"].append(name)
            _merge(tables, extra, answer.result())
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
