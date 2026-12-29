"""Signing in: who is there. It gives no rights yet, so nothing is protected by it.

    PORTAL_SIGN_IN_ADDRESS   the address of this portal in the browser, such as http://localhost:8100. The
                             provider must know <address>/api/sign_in/return: it sends people back there.

The settings of the provider are in portal_server/connectors/openid_connect.py. With some of them and not all
the server does not start: nobody should think that signing in works when it does not.

- A session is in the memory of this server, and the browser has only its random name in a cookie. A restart
  ends them all. Kept is the id and the name of the person; the tokens of the provider are dropped at once.
- Browsers send the cookies of `localhost` to every port, so another program of this computer sees the cookie
  when somebody opens the same path there.
- Every handler here is `async` and the store is used without waiting in between, so it needs no lock.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from portal_server import connectors
from portal_server.connections import Additions, AwayError, Json
from portal_server.connectors import Person, SignInError

PREFIX = "PORTAL_SIGN_IN_"
ADDRESS = f"{PREFIX}ADDRESS"
PATH = "/api/sign_in"
COOKIE = "portal_session"
STARTED_SECONDS = 10 * 60
SIGNED_IN_SECONDS = 8 * 60 * 60
MOST = 1000
"""Sessions of each kind, started and signed in. The oldest one makes room."""
THIS_COMPUTER = ("localhost", "127.0.0.1", "::1")
USUAL_PORT = {"http": 80, "https": 443}
NAMELESS = "Signed in"
"""For a provider that gives no name. Its other fields can hold an e-mail address."""

Connect = Callable[[Mapping[str, str]], connectors.SignIn | None]


def connect(settings: Mapping[str, str], tools: Sequence[Connect], known: Sequence[str]) -> SignIn | None:
    given = {name for name, value in settings.items() if name.startswith(PREFIX) and value}
    if unknown := given - {*known, ADDRESS}:
        raise ValueError(f"unknown setting {', '.join(sorted(unknown))}")
    if not given:
        return None
    if ADDRESS not in given:
        raise ValueError(f"signing in needs {ADDRESS} too")
    tool = next((tool for make in tools if (tool := make(settings))), None)
    if tool is None:
        raise ValueError(f"signing in needs {' and '.join(known)} too")
    names = (settings.get("PORTAL_NAMES") or "localhost,127.0.0.1").split(",")
    return SignIn(tool, _own_address(settings[ADDRESS], names))


def _own_address(address: str, names: Sequence[str]) -> str:
    """As a browser writes it: a usual port is left out."""
    parts = urlsplit(address)
    if (
        parts.scheme not in USUAL_PORT
        or parts.path.strip("/")
        or parts.query
        or parts.fragment
        or parts.username
    ):
        raise ValueError(f"{ADDRESS} must look like http://localhost:8100")
    if parts.hostname not in THIS_COMPUTER:
        raise ValueError(f"{ADDRESS} must be this computer: nobody's role is checked yet")
    if parts.hostname not in names:
        raise ValueError(f"the name in {ADDRESS} must be in PORTAL_NAMES")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = "" if parts.port in (None, USUAL_PORT[parts.scheme]) else f":{parts.port}"
    return f"{parts.scheme}://{host}{port}"


@dataclass
class Session:
    ends: float
    started: dict[str, Any] = field(default_factory=dict)
    """What the connector must find again when the person comes back."""
    person: Person | None = None
    problem: str = ""


class Sessions:
    def __init__(self) -> None:
        self._all: dict[str, Session] = {}

    def __len__(self) -> int:
        return len(self._all)

    def find(self, name: str | None) -> Session | None:
        session = self._all.get(name or "")
        return session if session and session.ends > time.time() else None

    def add(self, person: Person | None = None) -> tuple[str, Session]:
        now = time.time()
        self._all = {name: session for name, session in self._all.items() if session.ends > now}
        same = [name for name, session in self._all.items() if bool(session.person) == bool(person)]
        for name in same[: max(len(same) - MOST + 1, 0)]:
            del self._all[name]
        name = secrets.token_urlsafe(32)
        session = Session(now + (SIGNED_IN_SECONDS if person else STARTED_SECONDS), person=person)
        self._all[name] = session
        return name, session

    def end(self, name: str | None) -> None:
        self._all.pop(name or "", None)


class SignIn:
    kind = "sign_in"

    def __init__(self, tool: connectors.SignIn, address: str) -> None:
        self.tool, self.title = tool, tool.title
        self._address = address
        self._sessions = Sessions()

    def read(self, tables: Sequence[Json]) -> Additions:
        return Additions()

    def routes(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route("/start", self._start, methods=["GET"], response_model=None)
        router.add_api_route("/return", self._return, methods=["GET"], response_model=None)
        router.add_api_route("/me", self._me, methods=["GET"], response_model=None)
        router.add_api_route("/end", self._end, methods=["POST"], response_model=None)
        return router

    async def _start(self, request: Request) -> Response:
        # `localhost` and `127.0.0.1` do not share cookies, and the provider sends people back to one of them.
        if request.headers.get("host") != urlsplit(self._address).netloc:
            return RedirectResponse(f"{self._address}{PATH}/start", status_code=302)
        name, session = self._session(request)
        try:
            request.scope["session"] = session.started
            answer = RedirectResponse(
                await self.tool.start(request, f"{self._address}{PATH}/return"), status_code=302
            )
        except AwayError as error:
            session.problem = str(error)
            answer = self._home()
        self._remember(answer, name, session)
        return answer

    async def _return(self, request: Request) -> Response:
        name, session = self._session(request)
        request.scope["session"] = session.started
        try:
            person = await self.tool.finish(request)
        except (AwayError, SignInError) as error:
            session.problem = str(error)
        else:
            # A new name: whoever knew the old one is not signed in.
            self._sessions.end(name)
            name, session = self._sessions.add(person)
        answer = self._home()
        self._remember(answer, name, session)
        return answer

    async def _me(self, request: Request) -> Response:
        session = self._sessions.find(request.cookies.get(COOKIE))
        person = session.person if session else None
        content: Json = {"person": {"name": person.name or NAMELESS} if person else None}
        if session and session.problem:
            content["problem"], session.problem = session.problem, ""
        return JSONResponse(content)

    async def _end(self, request: Request) -> Response:
        self._sessions.end(request.cookies.get(COOKIE))
        answer = JSONResponse({"person": None})
        answer.delete_cookie(COOKIE, path=PATH, httponly=True, samesite="lax")
        return answer

    def _session(self, request: Request) -> tuple[str, Session]:
        name = request.cookies.get(COOKIE, "")
        session = self._sessions.find(name)
        return (name, session) if session else self._sessions.add()

    def _home(self) -> RedirectResponse:
        """Always the same place, and without what the provider added to the address."""
        return RedirectResponse(f"{self._address}/", status_code=302)

    def _remember(self, answer: Response, name: str, session: Session) -> None:
        answer.set_cookie(
            COOKIE,
            name,
            max_age=max(int(session.ends - time.time()), 0),
            path=PATH,
            secure=self._address.startswith("https:"),
            httponly=True,
            samesite="lax",
        )
