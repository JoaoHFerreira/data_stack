"""Trino: the numbers of a gold table, split and filtered as a person chooses, and the rows behind one.

PORTAL_TRINO_URL   address of Trino, such as http://localhost:8080. Without it, not connected.

The portal asks as the user `portal`. k8s/charts/trino/files/etc says what it may do there: read gold, nothing
else, with a limit on time, bytes and queries at the same time that it cannot raise. The limits here are a
second line: they also hold when Trino does not answer, and stop a query when the person leaves.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Field

from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, Json
from portal_server.questions import (
    CATALOG,
    MOST_RESULTS,
    MOST_VALUES,
    GoldTable,
    Label,
    Question,
    QuestionError,
    Recipe,
    gold_table,
    values,
)

log = logging.getLogger("portal_server")

USER = "portal"
REQUEST_TIMEOUT = 5.0
VISIT_SECONDS = 8.0
"""Less than the time a page waits for the tools."""
QUESTION_SECONDS = 35.0
"""Trino stops a query of the portal after 30 seconds, and says why."""
AT_THE_SAME_TIME = 3
"""As in resource-groups.json of the chart."""
IN_LINE_SECONDS = 5.0
LARGEST = 20_000_000
"""Bytes of one answer of Trino."""
LEFT = 499
# The protocol asks to repeat a request that is answered with one of these.
AGAIN = (429, 502, 503, 504)
REASONS = {
    "SERVER_STARTING_UP": "The query engine is still starting. Try again in a minute.",
    "EXCEEDED_TIME_LIMIT": "This takes too long, so it was stopped. Choose fewer rows with a filter.",
    "EXCEEDED_SCAN_LIMIT": "This reads too much data, so it was stopped.",
    "QUERY_QUEUE_FULL": "Many people are asking now. Try again in a moment.",
    "TABLE_NOT_FOUND": "The query engine does not have this table yet.",
    "SCHEMA_NOT_FOUND": "The query engine does not have this table yet.",
}
OTHER_REASON = "The query engine cannot answer this now. The log of the portal says why."
REGISTERED = (
    f"SELECT table_schema, table_name, column_name FROM {CATALOG}.information_schema.columns "
    "WHERE table_schema <> 'information_schema'"
)
# Trino talks to us directly, not through a proxy of this computer.
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


class Query:
    """One statement in Trino's protocol: post it, then follow `nextUri` until there is none."""

    def __init__(self, url: str, sql: str) -> None:
        self._url = url
        self._kinds: list[str] = []
        self._next: str | None = None
        self.rows: list[list[Any]] = []
        self._read(self._send("/v1/statement", "POST", sql.encode()))

    @property
    def is_running(self) -> bool:
        return self._next is not None

    def advance(self) -> None:
        """Asks for more. Trino answers within about a second, also when there is nothing yet."""
        if self._next:
            self._read(self._send(self._next, "GET"))

    def cancel(self) -> None:
        if self._next:
            address, self._next = self._next, None
            try:
                self._send(address, "DELETE")
            except AwayError:
                log.warning("a query could not be cancelled; Trino stops it by itself")

    def _send(self, path: str, method: str, body: bytes | None = None) -> Json | None:
        headers = {"X-Trino-User": USER, "X-Trino-Source": "portal"}
        request = urllib.request.Request(self._url + path, body, headers, method=method)  # noqa: S310
        try:
            with _open(request, timeout=REQUEST_TIMEOUT) as answer:
                text = answer.read(LARGEST)
            return dict(json.loads(text)) if text else {}
        except urllib.error.HTTPError as error:
            if error.code in AGAIN and method == "GET":
                time.sleep(0.2)
                return None
            raise AwayError(f"The query engine answers with an error ({error.code}).") from None
        except (OSError, http.client.HTTPException):
            raise AwayError("The query engine does not answer.") from None
        except (ValueError, TypeError):
            raise AwayError("The answer of the query engine cannot be read.") from None

    def _read(self, answer: Json | None) -> None:
        if answer is None:
            return
        following = urllib.parse.urlsplit(answer.get("nextUri", ""))
        # Only its path: the address that Trino knows itself by may not be the one we reach it by.
        self._next = following.path or None
        if error := answer.get("error"):
            self._next = None
            name = str(error.get("errorName"))
            log.warning("Trino: %s: %s", name, error.get("message"))
            raise AwayError(REASONS.get(name, OTHER_REASON))
        self._kinds = [column["type"] for column in answer.get("columns", [])] or self._kinds
        self.rows += [list(map(_value, self._kinds, row)) for row in answer.get("data", [])]


def _value(kind: str, value: Any) -> Any:
    return Decimal(value) if kind.startswith("decimal") and value is not None else value


class LeftError(Exception):
    """The person has closed the page, or has already asked something else."""


class Trino:
    name = "trino"

    def __init__(self, url: str, repository: Path) -> None:
        self._url, self._repository = url.rstrip("/"), repository
        self._running = 0

    def read(self, tables: Sequence[Json]) -> Additions:
        """Which gold tables can be asked, and what about them."""
        query, end = Query(self._url, REGISTERED), time.monotonic() + VISIT_SECONDS
        while query.is_running:
            if time.monotonic() > end:
                query.cancel()
                raise AwayError("The query engine does not answer in time.")
            query.advance()
        there: dict[tuple[str, str], set[str]] = {}
        for schema, name, column in query.rows:
            there.setdefault((schema, name), set()).add(column)
        gold = [table for table in tables if table["layer"] == "gold"]
        return Additions({table["id"]: _ask(gold_table(table), there) for table in gold})

    def routes(self) -> APIRouter:
        router = APIRouter()

        @router.post("/ask")
        async def ask(request: Request, recipe: Recipe) -> Response:
            return await self._answer(request, lambda: self._result(request, recipe))

        @router.post("/explain")
        async def explain(
            request: Request, recipe: Recipe, labels: Annotated[list[Label], Field(max_length=10)]
        ) -> Response:
            return await self._answer(request, lambda: self._behind(request, recipe, labels))

        @router.get("/values/{table}/{column}")
        async def names(request: Request, table: str, column: str) -> Response:
            return await self._answer(request, lambda: self._values(request, table, column))

        return router

    async def _answer(self, request: Request, work: Callable[[], Any]) -> Response:
        try:
            await self._wait_in_line(request)
        except AwayError as error:
            return JSONResponse({"error": str(error)}, 503)
        except LeftError:
            return Response(status_code=LEFT)
        self._running += 1
        try:
            return JSONResponse(_plain(await work()))
        except QuestionError as error:
            return JSONResponse({"error": str(error)}, 422)
        except AwayError as error:
            return JSONResponse({"error": str(error)}, 503)
        except LeftError:
            return Response(status_code=LEFT)
        finally:
            self._running -= 1

    async def _wait_in_line(self, request: Request) -> None:
        end = time.monotonic() + IN_LINE_SECONDS
        while self._running >= AT_THE_SAME_TIME:
            if time.monotonic() > end:
                raise AwayError(REASONS["QUERY_QUEUE_FULL"])
            if await request.is_disconnected():
                raise LeftError
            await asyncio.sleep(0.1)

    async def _result(self, request: Request, recipe: Recipe) -> Json:
        sql = Question(await self._table(recipe.base), recipe).result()
        rows = await self._run(request, sql, MOST_RESULTS + 1)
        return {"rows": rows[:MOST_RESULTS], "more": len(rows) > MOST_RESULTS, "sql": sql}

    async def _behind(self, request: Request, recipe: Recipe, labels: Sequence[Label]) -> Json:
        table = await self._table(recipe.base)
        question = Question(table, recipe)
        ((count, *found),) = await self._run(request, question.total(labels), 1)
        numbers = dict(zip(question.needed, found, strict=True))
        sql = question.rows(labels)
        return {
            "count": count,
            "numbers": [
                {"column": name, "value": numbers[name], "parts": _checked(name, parts, numbers)}
                for name, parts in question.numbers.items()
            ],
            "columns": table.columns,
            "rows": await self._run(request, sql, MOST_RESULTS),
            "sql": sql,
        }

    async def _values(self, request: Request, table_id: str, column: str) -> Json:
        sql = values(await self._table(table_id), column)
        found = [value for (value,) in await self._run(request, sql, MOST_VALUES)]
        return {"values": found, "more": len(found) == MOST_VALUES}

    async def _table(self, table_id: str) -> GoldTable:
        # Read again for each question: a column that was marked personal a moment ago is not shown any more.
        tables = (await asyncio.to_thread(read_catalog, self._repository))["tables"]
        found = next((gold_table(table) for table in tables if table["id"] == table_id), None)
        if found is None:
            raise QuestionError("This table cannot be asked.")
        return found

    async def _run(self, request: Request, sql: str, most: int) -> list[list[Any]]:
        end = time.monotonic() + QUESTION_SECONDS
        query = await asyncio.to_thread(Query, self._url, sql)
        try:
            while query.is_running and len(query.rows) < most:
                if await request.is_disconnected():
                    raise LeftError
                if time.monotonic() > end:
                    raise AwayError(REASONS["EXCEEDED_TIME_LIMIT"])
                await asyncio.to_thread(query.advance)
        finally:
            await asyncio.to_thread(query.cancel)
        return query.rows[:most]


def _ask(table: GoldTable | None, there: Mapping[tuple[str, str], set[str]]) -> Json:
    if table is None:
        return {"noAsk": "Nobody has written down yet what its columns mean."}
    columns = there.get((table.schema, table.name))
    if columns is None:
        return {"noAsk": "The query engine does not have this table yet."}
    if not columns.issuperset(table.columns):
        return {"noAsk": "The query engine has an older version of this table."}
    if not table.totals:
        return {"noAsk": "Its SQL does not prove that a number may be added up."}
    return {
        "ask": {"numbers": list(table.totals), "splits": list(table.splits), "money": sorted(table.money)}
    }


def _checked(name: str, parts: Sequence[tuple[int, str]], numbers: Mapping[str, Any]) -> list[Json]:
    """What a number is made of, only when the numbers of the lake agree with the SQL."""
    if any(numbers[part] is None for _, part in parts):
        return []
    if sum(sign * numbers[part] for sign, part in parts) != numbers[name]:
        return []
    return [{"sign": sign, "column": part, "value": numbers[part]} for sign, part in parts]


def _plain(answer: Any) -> Any:
    """Decimals as numbers of JSON."""
    return json.loads(json.dumps(answer, default=float))


def connect(settings: Mapping[str, str], repository: Path) -> Trino | None:
    url = settings.get("PORTAL_TRINO_URL", "")
    return Trino(url, repository) if url else None
