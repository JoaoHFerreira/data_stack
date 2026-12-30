"""Trino, a query engine.

PORTAL_TRINO_URL   address of Trino, such as http://localhost:8080. Without it, not connected.

The portal asks as the user `portal`. k8s/charts/trino/files/etc says what it may do there: read gold and
clean tables, nothing else, with a limit on time, bytes and queries at the same time that it cannot raise.
The program of api/ has a user of its own. The user is no setting: that could give the portal more rights.
"""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from portal_server.connectors import (
    CATALOG,
    NO_REASON,
    NOT_THERE,
    STARTING,
    TOO_MANY,
    TOO_MUCH,
    TOO_SLOW,
    AwayError,
)

Json = dict[str, Any]

log = logging.getLogger("portal_server")

USER = "portal"
REQUEST_TIMEOUT = 5.0
LARGEST = 20_000_000
"""Bytes of one answer of Trino."""
# The protocol asks to repeat a request that is answered with one of these.
AGAIN = (429, 502, 503, 504)
REASONS = {
    "SERVER_STARTING_UP": STARTING,
    "EXCEEDED_TIME_LIMIT": TOO_SLOW,
    "EXCEEDED_SCAN_LIMIT": TOO_MUCH,
    "QUERY_QUEUE_FULL": TOO_MANY,
    "TABLE_NOT_FOUND": NOT_THERE,
    "SCHEMA_NOT_FOUND": NOT_THERE,
}
REGISTERED = (
    f"SELECT table_schema, table_name, column_name FROM {CATALOG}.information_schema.columns "
    "WHERE table_schema <> 'information_schema'"
)
# Trino talks to us directly, not through a proxy of this computer.
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


class Query:
    """One statement in Trino's protocol: post it, then follow `nextUri` until there is none."""

    def __init__(self, url: str, sql: str, user: str = USER) -> None:
        self._url, self.sql, self._user = url, sql, user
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
        headers = {"X-Trino-User": self._user, "X-Trino-Source": self._user}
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
            raise AwayError(REASONS.get(name, NO_REASON))
        self._kinds = [column["type"] for column in answer.get("columns", [])] or self._kinds
        self.rows += [list(map(_value, self._kinds, row)) for row in answer.get("data", [])]


def _value(kind: str, value: Any) -> Any:
    return Decimal(value) if kind.startswith("decimal") and value is not None else value


class Trino:
    title = "Trino"

    def __init__(self, url: str, user: str = USER) -> None:
        self._url, self._user = url.rstrip("/"), user

    def asking_as(self, user: str) -> Trino:
        return Trino(self._url, user)

    def registered(self) -> Query:
        return Query(self._url, REGISTERED, self._user)

    def start(self, sql: str) -> Query:
        return Query(self._url, sql, self._user)


def connect(settings: Mapping[str, str]) -> Trino | None:
    url = settings.get("PORTAL_TRINO_URL", "")
    return Trino(url) if url else None
