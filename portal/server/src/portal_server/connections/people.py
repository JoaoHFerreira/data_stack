"""Who has which role: the addresses of an admin. Only here is a role checked, and nowhere else yet.

    PORTAL_DATABASE           address without a password, such as postgresql://localhost:5432/portal. On
                              another computer it needs sslmode=verify-full
    PORTAL_DATABASE_PASSWORD  the password of portal_app. The one of portal_owner is not for the server
    PORTAL_FIRST_ADMIN        the id of one person. They are admin after signing in, as long as nobody is

Without them the portal keeps nobody, and has none of these addresses. The database being away closes them and
the sign-in (503), and nothing else.

What is refused, in this order: nobody signed in or somebody who left (401), the database away (503), not an
admin (403), a question that makes no sense (422).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from portal_server.connections import Additions, AwayError, Json
from portal_server.database import ChangeError, read_address, read_changes
from portal_server.people_store import (
    EVERY_DOMAIN,
    LEFT,
    Known,
    LeftError,
    NotAdminError,
    OutdatedError,
    PeopleStore,
    RefusedError,
)

log = logging.getLogger("portal_server")

DATABASE, PASSWORD, FIRST_ADMIN = "PORTAL_DATABASE", "PORTAL_DATABASE_PASSWORD", "PORTAL_FIRST_ADMIN"
Number = Annotated[int, Field(strict=True, ge=1, lt=2**63)]


class _Asked(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Give(_Asked):
    person: Number
    role: Literal["reader", "builder", "approver", "admin"]
    domain: str

    @model_validator(mode="after")
    def _admin_is_for_all(self) -> Self:
        if self.role == "admin" and self.domain != EVERY_DOMAIN:
            raise ValueError("An admin is always admin of every domain.")
        return self


class Take(_Asked):
    grant: Number


class Left(_Asked):
    person: Number


class SignedIn(Protocol):
    """What the sign-in knows about a request."""

    def who(self, request: Request) -> Known | None: ...

    def forget(self, request: Request) -> None: ...


def connect(settings: Mapping[str, str]) -> PeopleStore | None:
    """Stops the start when the settings or the tables are not right, and not when the database is away."""
    address, password = settings.get(DATABASE), settings.get(PASSWORD)
    if not address:
        if password or settings.get(FIRST_ADMIN):
            raise ValueError(f"{PASSWORD} and {FIRST_ADMIN} need {DATABASE} too")
        return None
    if not password:
        raise ValueError(f"{DATABASE} needs {PASSWORD} too")
    try:
        store = PeopleStore(read_address(address), password, read_changes(), settings.get(FIRST_ADMIN) or "")
        store.check()
    except (ChangeError, OutdatedError) as error:
        raise ValueError(str(error)) from None
    except AwayError as error:
        log.warning("%s The rest of the portal works.", error)
    return store


class People:
    kind = "people"
    title = "People and roles"

    def __init__(self, store: PeopleStore, sign_in: SignedIn, repository: Path) -> None:
        self._store, self._sign_in = store, sign_in
        self._tables = repository / "analytics/tables"

    def read(self, tables: Sequence[Json]) -> Additions:
        # It does not ask the database: no page waits for that.
        return Additions()

    def routes(self) -> APIRouter:
        router = APIRouter()
        for name, work in (("roles", self._roles), ("without_role", self._without_role)):
            router.add_api_route(f"/{name}", self._for_admin(work), methods=["GET"], response_model=None)
        for name, change in (("give", self._give), ("take", self._take), ("left", self._left)):
            router.add_api_route(f"/{name}", self._for_admin(change), methods=["POST"], response_model=None)
        return router

    def _for_admin(self, work: _Work) -> _Handler:
        async def answer(request: Request) -> Response:
            try:
                asker = self._sign_in.who(request)
                if asker is None:
                    return _error("Sign in first.", 401)
                # Before the question is read. A change looks again, together with what it does.
                await self._store.ask(self._store.must_be_admin, asker)
                return JSONResponse(jsonable_encoder(await work(asker, await request.body())))
            except LeftError:
                self._sign_in.forget(request)
                return _error(LEFT, 401)
            except AwayError as error:
                return _error(str(error), 503)
            except NotAdminError:
                return _error("Only an admin may see or change this.", 403)
            except RefusedError as error:
                return _error(str(error), 422)

        return answer

    async def _roles(self, asker: Known, _: bytes) -> Json:
        roles = await self._store.ask(self._store.list_roles, asker)
        return {"roles": roles, "domains": self._domains()}

    async def _without_role(self, asker: Known, _: bytes) -> Json:
        return {"people": await self._store.ask(self._store.list_without_role, asker)}

    async def _give(self, asker: Known, body: bytes) -> Json:
        asked = _read(Give, body)
        if asked.domain not in self._domains():
            raise RefusedError("There is no such domain.")
        await self._store.ask(self._store.give, asker, asked.person, asked.role, asked.domain)
        return {"done": True}

    async def _take(self, asker: Known, body: bytes) -> Json:
        await self._store.ask(self._store.take, asker, _read(Take, body).grant)
        return {"done": True}

    async def _left(self, asker: Known, body: bytes) -> Json:
        await self._store.ask(self._store.left, asker, _read(Left, body).person)
        return {"done": True}

    def _domains(self) -> list[str]:
        return [EVERY_DOMAIN, *sorted({path.name for path in self._tables.glob("*/*") if path.is_dir()})]


class _Work(Protocol):
    async def __call__(self, asker: Known, body: bytes, /) -> Json: ...


class _Handler(Protocol):
    async def __call__(self, request: Request) -> Response: ...


def _read[T: _Asked](shape: type[T], body: bytes) -> T:
    try:
        return shape.model_validate_json(body)
    except ValidationError as error:
        first = error.errors()[0]
        if first["type"] == "value_error":
            raise RefusedError(str(first["ctx"]["error"])) from None
        place = ".".join(str(part) for part in first["loc"])
        raise RefusedError(f"This cannot be read: {place or 'JSON'}: {first['msg']}.") from None


def _error(sentence: str, status: int) -> Response:
    return JSONResponse({"error": sentence}, status)
