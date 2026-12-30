"""data-api: gives the numbers of analytics/apis to programs on this computer.

DATA_API_REPOSITORY  the copy of the repository to read (default: the one this file is in)
DATA_API_HOST        address to listen on: 127.0.0.1 (default), localhost or ::1. Another one is refused:
                     there are no keys yet, so it cannot know who asks
DATA_API_PORT        default 8200

The query engine has the settings of the portal: PORTAL_TRINO_URL, or PORTAL_DUCKDB with PORTAL_LAKE_...
(portal_server/connectors). The files are read once, at the start.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from portal_server.api_checks import read_apis
from portal_server.connections.known import query_engine
from portal_server.connectors.trino import Trino

from data_api.app import create_app

ROOT = Path(__file__).resolve().parents[3]
USER = "data-api"
"""In Trino: it reads only gold, one question at a time (k8s/charts/trino)."""
ONLY_HERE = ("127.0.0.1", "localhost", "::1")


def prepared(settings: Mapping[str, str]) -> tuple[FastAPI, str, int]:
    host = settings.get("DATA_API_HOST") or ONLY_HERE[0]
    if host not in ONLY_HERE:
        raise SystemExit(
            f"DATA_API_HOST must be one of {', '.join(ONLY_HERE)}: without keys everybody could ask"
        )
    tool = query_engine(settings)
    if tool is None:
        raise SystemExit("There is no query engine: set PORTAL_TRINO_URL, or PORTAL_DUCKDB=yes with the lake")
    if isinstance(tool, Trino):
        tool = tool.asking_as(USER)
    apis, mistakes = read_apis(Path(settings.get("DATA_API_REPOSITORY") or ROOT), datetime.now(UTC).date())
    if mistakes or not apis:
        raise SystemExit("\n".join(mistakes or ["there is no API in analytics/apis"]))
    return create_app(apis, tool), host, int(settings.get("DATA_API_PORT") or 8200)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app, host, port = prepared(os.environ)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
