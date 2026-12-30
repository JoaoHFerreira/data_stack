"""The web server: the page of the portal, and the data it asks for."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from portal_server.access import Gate, NotAllowedError, rights_of
from portal_server.catalog import Json, read_catalog
from portal_server.connections import Connection, add_connections
from portal_server.connections.people import People
from portal_server.pipelines import ReadError
from portal_server.visible import visible

log = logging.getLogger("portal_server")

HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    # The page is one file and talks to this server only.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:; "
        "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


class AddHeaders:
    """Not `@app.middleware`: behind that, a route cannot see that the person left (query_engine.py)."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        await self._app(scope, receive, send_with_headers)


class OnlyThisPage:
    """Another web page in the same browser can send something to this computer. The browser says so."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in ("GET", "HEAD")
            and not _from_here(Headers(scope=scope))
        ):
            answer = JSONResponse({"error": "Only a page of the portal may send this."}, status_code=403)
            await answer(scope, receive, send)
            return
        await self._app(scope, receive, send)


def _from_here(headers: Headers) -> bool:
    """A browser sends `Origin` with each POST, and another program has none. A form cannot send JSON."""
    origin = headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != headers.get("host"):
        return False
    kind = headers.get("content-type", "").partition(";")[0]
    return kind.strip().lower() == "application/json"


def create_app(repository: Path, page: Path, hosts: list[str], found: Sequence[Connection] = ()) -> FastAPI:
    app = FastAPI(title="Data portal", docs_url=None, redoc_url=None, openapi_url=None)
    # The last one added is asked first. Without roles only this computer may ask: another web site must not
    # reach it under its own name.
    app.add_middleware(Gate, people=next((one.gate for one in found if isinstance(one, People)), None))
    app.add_middleware(OnlyThisPage)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.add_middleware(AddHeaders)

    @app.exception_handler(ReadError)
    async def not_readable(_: Request, error: ReadError) -> JSONResponse:
        log.error("%s", error)
        return JSONResponse({"error": str(error)}, status_code=503)

    @app.exception_handler(NotAllowedError)
    async def not_allowed(_: Request, error: NotAllowedError) -> JSONResponse:
        return JSONResponse({"error": str(error)}, status_code=403)

    @app.get("/")
    def index() -> HTMLResponse:
        try:
            text = page.read_text()
        except OSError as error:
            raise ReadError("the page is not built: make -C portal build") from error
        # The page asks the server only when it comes from one. Opened as a file it shows sample data.
        return HTMLResponse(text.replace("<html", '<html data-server="yes"', 1))

    @app.get("/api/health")
    def health() -> Json:
        return {"status": "ok"}

    @app.get("/api/catalog")
    def catalog(request: Request) -> Json:
        # Read again for each visit: it takes a moment, and a changed file shows at once.
        content = read_catalog(repository)
        for problem in content["problems"]:
            log.warning("%s", problem)
        everything = {"version": _version(repository), **add_connections(content, found)}
        return visible(everything, rights_of(request))

    for connection in found:
        if router := connection.routes():
            app.include_router(router, prefix=f"/api/{connection.kind}")

    return app


def _version(repository: Path) -> str | None:
    try:
        command = ["git", "-C", str(repository), "rev-parse", "--short", "HEAD"]
        return subprocess.run(command, capture_output=True, text=True, check=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
