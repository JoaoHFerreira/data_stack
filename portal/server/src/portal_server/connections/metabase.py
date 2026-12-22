"""Metabase: the link to each dashboard that uses a table. Only GET, only the search of dashboards.

    PORTAL_METABASE_URL           address of Metabase that the server uses, such as http://metabase:3000.
                                  Without it, not connected.
    PORTAL_METABASE_BROWSER_URL   address as a person's browser reaches it: the links go there.
                                  Default: the same.
    PORTAL_METABASE_API_KEY       an API key of a group that may only view the collection "From Git"
                                  (analytics/README.md, "Which dashboards use a table").

Which dashboards use a table comes from the files (dashboards.py). Metabase only gives the id of each one,
found by its name in the collection "From Git": its id differs from one Metabase to another, so it is
never written down. A dashboard that Metabase does not have there has no link: it is never invented.
"""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from portal_server.connections import Additions, AwayError, Json

log = logging.getLogger("portal_server")

COLLECTION = "From Git"
TIMEOUT = 3.0
"""Seconds per request."""
DEADLINE = 6.0
"""Seconds for all the names of one visit: less than the LIMIT of the connections."""
_LARGEST = 2_000_000
"""Bytes of one answer. A search for one name gives a few items."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Another address must never get the key."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


_open = urllib.request.build_opener(_NoRedirect).open


class Metabase:
    name = "metabase"

    def __init__(self, url: str, browser: str, key: str) -> None:
        self.url, self.browser, self.key = url.rstrip("/"), browser.rstrip("/"), key

    def routes(self) -> APIRouter | None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        if not self.key:
            raise AwayError("The portal has no key for Metabase.")
        names = sorted({dashboard["name"] for table in tables for dashboard in table.get("dashboards", [])})
        ids = self._ids(names)
        news = {}
        for table in tables:
            if dashboards := table.get("dashboards"):
                news[table["id"]] = {
                    "dashboards": [{**item, "link": self._link(ids[item["name"]])} for item in dashboards]
                }
        return Additions(news)

    def _ids(self, names: Sequence[str]) -> dict[str, int | None]:
        """Name -> id of the dashboard in the collection From Git, None when there is none."""
        end = time.monotonic() + DEADLINE
        found: dict[str, int | None] = {}
        for name in names:
            left = end - time.monotonic()
            if left <= 0:
                raise AwayError("Metabase does not answer in time.")
            answer = self._get("/api/search", min(TIMEOUT, left), models="dashboard", q=name)
            found[name] = _id_in_git(answer, name)
        return found

    def _link(self, id: int | None) -> str | None:
        return None if id is None else f"{self.browser}/dashboard/{id}"

    def _get(self, path: str, timeout: float, **parameters: str) -> Json:
        address = f"{self.url}{path}?{urllib.parse.urlencode(parameters)}"
        request = urllib.request.Request(address, headers={"x-api-key": self.key})
        try:
            with _open(request, timeout=timeout) as answer:
                content = json.loads(answer.read(_LARGEST))
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise AwayError("Metabase refuses the key of the portal.") from None
            raise AwayError(f"Metabase answers with an error ({error.code}).") from None
        except (OSError, http.client.HTTPException):
            raise AwayError("Metabase does not answer.") from None
        except (ValueError, TypeError):
            raise AwayError("The answer of Metabase cannot be read.") from None
        if not isinstance(content, dict) or not isinstance(content.get("data"), list):
            raise AwayError("The answer of Metabase cannot be read.")
        return content


def _id_in_git(answer: Json, name: str) -> int | None:
    for item in answer["data"]:
        collection = item.get("collection") or {}
        if item.get("name") == name and collection.get("name") == COLLECTION and not item.get("archived"):
            return int(item["id"])
    return None


def connect(settings: Mapping[str, str], repository: Path) -> Metabase | None:
    url = settings.get("PORTAL_METABASE_URL", "")
    if not url:
        return None
    browser = settings.get("PORTAL_METABASE_BROWSER_URL") or url
    # Both addresses reach the page or the log: only web addresses, and never one with a password in it.
    if not (_web(url) and _web(browser)):
        log.warning("PORTAL_METABASE_URL and PORTAL_METABASE_BROWSER_URL: http(s) and no user or password")
        return None
    return Metabase(url, browser, settings.get("PORTAL_METABASE_API_KEY", ""))


def _web(address: str) -> bool:
    parts = urllib.parse.urlsplit(address)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and "@" not in parts.netloc
