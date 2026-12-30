"""Questions to the query engine: how many at the same time, for how long, and stopped when nobody waits.

A second line behind the limits of the engine: these also hold when it does not answer. The program in api/
uses it too.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Request

from portal_server import connectors
from portal_server.connectors import TOO_MANY, TOO_SLOW, AwayError

QUESTION_SECONDS = 35.0
"""Trino stops a query of the portal after 30 seconds, and says why."""
IN_LINE_SECONDS = 5.0


class LeftError(Exception):
    """The one who asked has gone, or has already asked something else."""


class Line:
    def __init__(self, tool: connectors.QueryEngine, at_the_same_time: int) -> None:
        self._tool, self._most = tool, at_the_same_time
        self._running = 0

    @asynccontextmanager
    async def place(self, request: Request) -> AsyncIterator[None]:
        end = time.monotonic() + IN_LINE_SECONDS
        while self._running >= self._most:
            if time.monotonic() > end:
                raise AwayError(TOO_MANY)
            if await request.is_disconnected():
                raise LeftError
            await asyncio.sleep(0.1)
        self._running += 1
        try:
            yield
        finally:
            self._running -= 1

    async def rows(self, request: Request, sql: str, most: int) -> tuple[Sequence[Sequence[Any]], str]:
        """The rows, and the SQL as the engine was asked it."""
        end = time.monotonic() + QUESTION_SECONDS
        query = await asyncio.to_thread(self._tool.start, sql)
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
