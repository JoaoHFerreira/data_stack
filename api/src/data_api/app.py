"""The web server: GET /data/<domain>/<name>/v<version>, and nothing else.

There are no keys yet, so it answers only on its own computer (__main__.py). The numbers are calculated by
the portal's code: questions.py writes the SQL, with the formulas of analytics/metrics.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from email.utils import format_datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from portal_server.api_checks import WRITTEN, Api, Version
from portal_server.app import AddHeaders
from portal_server.connectors import AwayError, QueryEngine
from portal_server.line import LeftError, Line
from portal_server.questions import MOST_RESULTS, Question, QuestionError, quoted
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from data_api import values
from data_api.asked import Address, Asked, AskedError

HOSTS = ["localhost", "127.0.0.1"]
AT_THE_SAME_TIME = 1
"""Trino gives the user `data-api` one place. A second question waits here, and not there."""
LEFT = 499
Json = dict[str, Any]


class NoWebPage:
    """A web page in a browser on this computer could ask too. The browser says that it is one."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {name.decode("latin-1").lower(): value for name, value in scope["headers"]}
            if "origin" in headers or headers.get("sec-fetch-site", b"none") != b"none":
                await _refused(403, "A web page may not ask here.")(scope, receive, send)
                return
        await self._app(scope, receive, send)


def create_app(apis: Mapping[str, Api], tool: QueryEngine) -> FastAPI:
    app = FastAPI(title="Data API", docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(NoWebPage)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)
    app.add_middleware(AddHeaders)
    answers = Answers(apis, tool)

    @app.exception_handler(HTTPException)
    async def not_here(_: Request, error: HTTPException) -> JSONResponse:
        return _refused(error.status_code, str(error.detail), error.headers)

    @app.get("/data/{domain}/{name}/v{version}")
    async def data(request: Request, domain: str, name: str, version: str) -> Response:
        return await answers.answer(request, f"{domain}/{name}", version)

    return app


def _refused(status: int, why: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": why}, status, headers=dict(headers or {}))


class Answers:
    def __init__(self, apis: Mapping[str, Api], tool: QueryEngine) -> None:
        self._apis = apis
        self._line = Line(tool, AT_THE_SAME_TIME)

    async def answer(self, request: Request, name: str, number: str) -> Response:
        api = self._apis.get(name)
        version = api.version(number) if api else None
        if api is None or version is None:
            return _refused(404, "There is no such API or version.")
        if closed := self._closed(api, version):
            return closed
        headers = _end(version)
        try:
            asked = Address(api, version, request.url.query).asked()
            sql = Question(api.table, asked.recipe).result()
            async with self._line.place(request):
                # First the time, then the numbers: a table written in between looks too old, not too new.
                data_from = await self._written(request, api)
                rows, _ = await self._line.rows(request, sql, MOST_RESULTS + 1)
        except (AskedError, QuestionError) as error:
            return _refused(400, str(error), headers)
        except AwayError as error:
            return _refused(503, str(error), headers)
        except LeftError:
            return Response(status_code=LEFT)
        return JSONResponse(
            {
                "api": name,
                "version": version.version,
                "data_from": data_from,
                "rows": [_row(api, asked, row) for row in rows[:MOST_RESULTS]],
                "more": len(rows) > MOST_RESULTS,
            },
            headers=headers,
        )

    def _closed(self, api: Api, version: Version) -> Response | None:
        """The end counts more than a stop: after it there is nothing to wait for."""
        if version.has_ended(_today()):
            return _refused(410, self._ended(api, version))
        if api.file.stopped:
            why = f"This API is stopped for now. Its owner is {api.file.owner}. Why: {api.file.stopped}"
            return _refused(503, why, _end(version))
        return None

    def _ended(self, api: Api, version: Version) -> str:
        if not api.file.newest.has_ended(_today()):
            return f"This version ended on {version.last_day}. The newest one is {self._newest(api)}"
        after = f"Nothing replaces it. Its owner is {api.file.owner}."
        if api.file.instead:
            after = f"Use {self._newest(self._apis[api.file.instead])}"
        return f"This API ended on {api.file.last_day}. {after}"

    @staticmethod
    def _newest(api: Api) -> str:
        return f"/data/{api.name}/v{api.file.newest.version}"

    async def _written(self, request: Request, api: Api) -> str | None:
        if not api.tells_when:
            return None
        sql = f"SELECT min({quoted(WRITTEN)}) AS written FROM {api.table.sql}"
        ((found,),), _ = await self._line.rows(request, sql, 1)
        return values.written(found)


def _row(api: Api, asked: Asked, row: Sequence[Any]) -> Json:
    count = len(asked.splits)
    labels = zip(asked.splits, asked.periods, row[:count], strict=True)
    numbers = zip(asked.numbers, row[count:], strict=True)
    return {
        **{name: values.label(value, period) for name, period, value in labels},
        **{name: values.number(value, api.table.shared[name].unit) for name, value in numbers},
    }


def _end(version: Version) -> dict[str, str]:
    """RFC 9745 and RFC 8594: since when it is old, and the moment after its last day."""
    if version.old_since is None or version.last_day is None:
        return {}
    return {
        "Deprecation": f"@{int(_midnight(version.old_since).timestamp())}",
        "Sunset": format_datetime(_midnight(version.last_day + timedelta(days=1)), usegmt=True),
    }


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def _today() -> date:
    return datetime.now(UTC).date()
