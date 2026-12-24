"""portal-server: serves the portal on this computer.

PORTAL_REPOSITORY  the copy of the repository to read (default: the one this file is in)
PORTAL_PAGE        the built page (default: portal/dist/index.html in it)
PORTAL_HOST        address to listen on (default 127.0.0.1: only this computer; there is no sign-in yet)
PORTAL_PORT        default 8100
PORTAL_NAMES       names under which it may be asked, with commas (default localhost,127.0.0.1)

Each tool has settings of its own, at the top of its module in portal_server/connectors. Without them the
page says that the tool is not connected.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import uvicorn

from portal_server.app import create_app
from portal_server.connections.known import connections

HERE = Path(__file__).resolve()
ONLY_HERE = ("127.0.0.1", "localhost", "::1")
DEPTH = 4  # portal/server/src/portal_server


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    repository = Path(os.environ.get("PORTAL_REPOSITORY") or HERE.parents[DEPTH])
    page = Path(os.environ.get("PORTAL_PAGE") or repository / "portal/dist/index.html")
    host = os.environ.get("PORTAL_HOST") or "127.0.0.1"
    found = connections(os.environ, repository)
    if any(connection.kind == "code_host" for connection in found) and host not in ONLY_HERE:
        raise SystemExit(
            "PORTAL_GIT and PORTAL_GITHUB_REPOSITORY let everybody who reaches the portal send requests: "
            "not with PORTAL_HOST"
        )
    hosts = (os.environ.get("PORTAL_NAMES") or "localhost,127.0.0.1").split(",")
    uvicorn.run(
        create_app(repository, page, hosts, found),
        host=host,
        port=int(os.environ.get("PORTAL_PORT") or 8100),
        log_level="warning",
    )


if __name__ == "__main__":
    main()
