"""The query engine: the numbers of a gold table, split as a person chooses, and the rows behind one. Also the
first rows of a gold table that nobody has asked for yet (try_gold.py).

The page sends a choice, never SQL: questions.py writes the query, with names that the catalog has. The
limits here are a second line behind those of the engine: they also hold when it does not answer, and stop a
query when the person leaves.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Field

from portal_server import connectors, requests
from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, Json
from portal_server.connectors import NOT_THERE, TOO_MANY, TOO_SLOW
from portal_server.questions import (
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
from portal_server.try_gold import MOST_TRIED, trial

VISIT_SECONDS = 8.0
"""Less than the time a page waits for the tools."""
QUESTION_SECONDS = 35.0
"""Trino stops a query of the portal after 30 seconds, and says why."""
AT_THE_SAME_TIME = 3
"""As in resource-groups.json of the trino chart."""
IN_LINE_SECONDS = 5.0
LEFT = 499


class LeftError(Exception):
    """The person has closed the page, or has already asked something else."""


class QueryEngine:
    kind = "query_engine"

    def __init__(self, tool: connectors.QueryEngine, repository: Path) -> None:
        self.tool, self.title, self._repository = tool, tool.title, repository
        self._running = 0

    def read(self, tables: Sequence[Json]) -> Additions:
        """Which gold tables can be asked, and what about them."""
        query, end = self.tool.registered(), time.monotonic() + VISIT_SECONDS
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

        @router.post("/try")
        async def try_it(request: Request, recipe: requests.Recipe) -> Response:
            return await self._answer(request, lambda: self._first_rows(request, recipe))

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
        except (QuestionError, requests.RequestError) as error:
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
                raise AwayError(TOO_MANY)
            if await request.is_disconnected():
                raise LeftError
            await asyncio.sleep(0.1)

    async def _result(self, request: Request, recipe: Recipe) -> Json:
        sql = Question(await self._table(recipe.base), recipe).result()
        rows, asked = await self._run(request, sql, MOST_RESULTS + 1)
        return {"rows": rows[:MOST_RESULTS], "more": len(rows) > MOST_RESULTS, "sql": asked}

    async def _behind(self, request: Request, recipe: Recipe, labels: Sequence[Label]) -> Json:
        table = await self._table(recipe.base)
        question = Question(table, recipe)
        ((count, *found),), _ = await self._run(request, question.total(labels), 1)
        numbers = dict(zip(question.needed, found, strict=True))
        rows, asked = await self._run(request, question.rows(labels), MOST_RESULTS)
        return {
            "count": count,
            "numbers": [
                {"column": name, "value": numbers[name], "parts": _checked(name, parts, numbers)}
                for name, parts in question.numbers.items()
            ],
            "columns": table.columns,
            "rows": rows,
            "sql": asked,
        }

    async def _first_rows(self, request: Request, recipe: requests.Recipe) -> Json:
        tried = trial(recipe, await self._tables())
        rows, asked = await self._run(request, tried.sql, MOST_TRIED + 1)
        return {
            "columns": [
                {"name": column.name, "stored": column.kind, "meaning": column.meaning}
                for column in tried.columns
            ],
            "rows": rows[:MOST_TRIED],
            "more": len(rows) > MOST_TRIED,
            "sql": asked,
        }

    async def _values(self, request: Request, table_id: str, column: str) -> Json:
        sql = values(await self._table(table_id), column)
        rows, _ = await self._run(request, sql, MOST_VALUES)
        found = [value for (value,) in rows]
        return {"values": found, "more": len(found) == MOST_VALUES}

    async def _table(self, table_id: str) -> GoldTable:
        found = next((gold_table(table) for table in await self._tables() if table["id"] == table_id), None)
        if found is None:
            raise QuestionError("This table cannot be asked.")
        return found

    async def _tables(self) -> Sequence[Json]:
        # Read again for each question: a column that was marked personal a moment ago is not shown any more.
        tables: Sequence[Json] = (await asyncio.to_thread(read_catalog, self._repository))["tables"]
        return tables

    async def _run(self, request: Request, sql: str, most: int) -> tuple[Sequence[Sequence[Any]], str]:
        """The rows, and the SQL as the engine was asked it."""
        end = time.monotonic() + QUESTION_SECONDS
        query = await asyncio.to_thread(self.tool.start, sql)
        try:
            while query.is_running and len(query.rows) < most:
                if await request.is_disconnected():
                    raise LeftError
                if time.monotonic() > end:
                    raise AwayError(TOO_SLOW)
                await asyncio.to_thread(query.advance)
        finally:
            await asyncio.to_thread(query.cancel)
        return query.rows[:most], query.sql


def _ask(table: GoldTable | None, there: Mapping[tuple[str, str], set[str]]) -> Json:
    if table is None:
        return {"noAsk": "Nobody has written down yet what its columns mean."}
    columns = there.get((table.schema, table.name))
    if columns is None:
        return {"noAsk": NOT_THERE}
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
