"""Who may use which address, and the one place that checks it before every one of them.

- ACCESS has every address. One that is not in it is closed, for everybody.
- The gate knows roles, not tables. An address about a table asks `rights_of(request)` for its domain, because
  the table can be in the question. A table that somebody may not see does not exist for them.
- Without people and roles (connections/people.py) nothing is checked, and only this computer can ask.
- The roles are read from the database at each request.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Protocol

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.routing import compile_path
from starlette.types import ASGIApp, Receive, Scope, Send

from portal_server.connectors import AwayError
from portal_server.people_store import EVERY_DOMAIN, LEFT, Known, LeftError, PeopleStore

Json = dict[str, Any]


class Need(Enum):
    NOTHING = auto()
    """No real data, or only about the one who asks."""
    READER = auto()
    """In one domain or more. The address itself looks at the domain."""
    BUILDER = auto()
    ADMIN = auto()


ACCESS: Mapping[tuple[str, str], Need] = {
    ("GET", "/"): Need.NOTHING,
    ("GET", "/api/health"): Need.NOTHING,
    ("GET", "/api/sign_in/start"): Need.NOTHING,
    ("GET", "/api/sign_in/return"): Need.NOTHING,
    ("GET", "/api/sign_in/me"): Need.NOTHING,
    ("POST", "/api/sign_in/end"): Need.NOTHING,
    ("GET", "/api/catalog"): Need.READER,
    ("GET", "/api/lake/rows/{table_id}"): Need.READER,
    ("POST", "/api/query_engine/ask"): Need.READER,
    ("POST", "/api/query_engine/explain"): Need.READER,
    ("GET", "/api/query_engine/values/{table}/{column}"): Need.READER,
    ("POST", "/api/query_engine/try"): Need.BUILDER,
    ("POST", "/api/code_host/preview"): Need.BUILDER,
    ("POST", "/api/code_host/propose"): Need.BUILDER,
    ("GET", "/api/people/roles"): Need.ADMIN,
    ("GET", "/api/people/without_role"): Need.ADMIN,
    ("POST", "/api/people/give"): Need.ADMIN,
    ("POST", "/api/people/take"): Need.ADMIN,
    ("POST", "/api/people/left"): Need.ADMIN,
}
PATTERNS = [(method, compile_path(path)[0], need) for (method, path), need in ACCESS.items()]
READERS = ("reader", "builder", "approver")
"""An admin is not among them: to read data they need a role of its own, which stays in the list."""
ROLES = {Need.READER: READERS, Need.BUILDER: ("builder",), Need.ADMIN: ("admin",)}
REFUSED = {
    Need.READER: "You have no role that lets you see tables. An admin can give you one.",
    Need.BUILDER: "Only somebody with the role builder may do this.",
    Need.ADMIN: "Only an admin may see or change this.",
}


class NotAllowedError(Exception):
    """The role is not enough, with a sentence that says for what."""


@dataclass(frozen=True)
class Rights:
    roles: frozenset[tuple[str, str]] = frozenset()
    """Role and domain."""
    everything: bool = False

    def reads(self, domain: str) -> bool:
        return self._has(READERS, domain)

    def builds(self, domain: str | None = None) -> bool:
        """Without a domain: in any."""
        return self._has(ROLES[Need.BUILDER], domain)

    def reads_all(self) -> bool:
        """The parts that nobody can put in a domain are only for them."""
        return self.everything or any(role in READERS and place == EVERY_DOMAIN for role, place in self.roles)

    def meets(self, need: Need) -> bool:
        return need is Need.NOTHING or self._has(ROLES[need], None)

    def tables(self, tables: Sequence[Json]) -> list[Json]:
        """The ones to read. A table of a source database is in no domain, so only the catalog shows those."""
        return [table for table in tables if self.everything or self.reads(domain_of(table) or "")]

    def _has(self, roles: Collection[str], domain: str | None) -> bool:
        return self.everything or any(
            role in roles and (domain is None or place in (domain, EVERY_DOMAIN))
            for role, place in self.roles
        )


NOBODY, EVERYTHING = Rights(), Rights(everything=True)


def domain_of(table: Json) -> str | None:
    """The folder in the lake, which is the one in analytics/tables. None: a table of a source database."""
    path = table.get("path")
    return str(path).split("/")[1] if path else None


def rights_of(request: Request) -> Rights:
    """What the gate found. Without the gate there is no answer, and so an error and no data."""
    found = request.scope["state"]["rights"]
    if not isinstance(found, Rights):
        raise TypeError("the gate did not look at this request")
    return found


class SignedIn(Protocol):
    """What the sign-in knows about a request."""

    def who(self, request: Request) -> Known | None: ...

    def forget(self, request: Request) -> None: ...


@dataclass(frozen=True)
class People:
    """Whom to ask who somebody is and what they may do."""

    store: PeopleStore
    sign_in: SignedIn


class Gate:
    def __init__(self, app: ASGIApp, people: People | None) -> None:
        self._app, self._people = app, people

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        found: Rights | Response = EVERYTHING
        if self._people:
            found = await _look(self._people, Request(scope))
        if isinstance(found, Response):
            await found(scope, receive, send)
            return
        scope.setdefault("state", {})["rights"] = found
        await self._app(scope, receive, send)


async def _look(people: People, request: Request) -> Rights | Response:
    """In this order: nobody signed in or somebody who left (401), the database away (503), the role (403)."""
    # Not request.url: that is made with the name of the host, which the one who asks can write.
    need = _need(request.method, request.scope["path"])
    if need is Need.NOTHING:
        return NOBODY
    asker = people.sign_in.who(request)
    if asker is None:
        return _refuse("Sign in first.", 401)
    try:
        about = await people.store.ask(people.store.about, asker)
    except LeftError:
        people.sign_in.forget(request)
        return _refuse(LEFT, 401)
    except AwayError as error:
        return _refuse(str(error), 503)
    rights = Rights(frozenset((role["role"], role["domain"]) for role in about["roles"]))
    if need is None:
        return _refuse("This address does not exist.", 403)
    return rights if rights.meets(need) else _refuse(REFUSED[need], 403)


def _need(method: str, path: str) -> Need | None:
    return next((need for of, pattern, need in PATTERNS if of == method and pattern.match(path)), None)


def _refuse(sentence: str, status: int) -> Response:
    return JSONResponse({"error": sentence}, status)
