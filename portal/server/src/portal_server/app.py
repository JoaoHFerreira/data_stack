"""The web server: the page of the portal, and the data it asks for."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Sequence
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from portal_server.catalog import Json, read_catalog
from portal_server.connections import Connection, add_connections
from portal_server.pipelines import ReadError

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
    """Not `@app.middleware`: behind that, a route cannot see that the person left (connections/trino.py)."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        await self._app(scope, receive, send_with_headers)


def create_app(repository: Path, page: Path, hosts: list[str], found: Sequence[Connection] = ()) -> FastAPI:
    app = FastAPI(title="Data portal", docs_url=None, redoc_url=None, openapi_url=None)
    # Without a sign-in only this computer may ask: another web site must not reach it under its own name.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.add_middleware(AddHeaders)

    @app.exception_handler(ReadError)
    async def not_readable(_: Request, error: ReadError) -> JSONResponse:
        log.error("%s", error)
        return JSONResponse({"error": str(error)}, status_code=503)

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
    def catalog() -> Json:
        # Read again for each visit: it takes a moment, and a changed file shows at once.
        content = read_catalog(repository)
        for problem in content["problems"]:
            log.warning("%s", problem)
        return {"version": _version(repository), **add_connections(content, found)}

    for connection in found:
        if router := connection.routes():
            app.include_router(router, prefix=f"/api/{connection.name}")

    return app


def _version(repository: Path) -> str | None:
    try:
        command = ["git", "-C", str(repository), "rev-parse", "--short", "HEAD"]
        return subprocess.run(command, capture_output=True, text=True, check=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
