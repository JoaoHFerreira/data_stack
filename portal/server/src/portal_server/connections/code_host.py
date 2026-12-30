"""The code host: what a person asks for becomes new files, and a proposal that somebody accepts.

`preview` shows the files and what is wrong with them, and `propose` sends them when nothing is wrong. Both
make the files again from the request, in a copy of the version that the proposal starts from: the page never
sends a file. Nobody signs in yet, so this works on this computer only (`app.py`, `__main__.py`).
"""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Field, TypeAdapter, ValidationError

from portal_server import api_checks, checks, connectors
from portal_server.access import NotAllowedError, Rights, rights_of
from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, Json
from portal_server.connections.oltp import Oltp
from portal_server.connectors import Change, ProposalError
from portal_server.requests import BringIn, BuildGold, GiveData, Plan, Platform, RequestError
from portal_server.visible import without_hidden_names

Asked = BringIn | BuildGold | GiveData
Planner = Callable[[Any, Platform], Plan]
REQUEST: TypeAdapter[Asked] = TypeAdapter(Annotated[Asked, Field(discriminator="kind")])
NO_DATABASES = "The company systems are not connected, so nobody can see what this table looks like."
NOT_RIGHT = "Nothing was sent, because the files are not right: "


@dataclass(frozen=True)
class _Made:
    plan: Plan
    problems: list[str]
    base: str


class CodeHost:
    kind = "code_host"

    def __init__(
        self,
        tool: connectors.CodeHost,
        writer: connectors.WritesPipelines,
        plans: Mapping[str, Planner],
        databases: Oltp | None,
    ) -> None:
        self.tool, self.title = tool, tool.title
        self._writer, self._plans, self._databases = writer, plans, databases
        # Each request unpacks the repository and starts two programs: one at a time.
        self._busy = threading.Lock()

    def read(self, tables: Sequence[Json]) -> Additions:
        return Additions(catalog={"proposals": [item.model_dump() for item in self.tool.proposals()]})

    def routes(self) -> APIRouter:
        router = APIRouter()

        @router.post("/preview")
        def preview(request: Request, body: Annotated[Any, Body()]) -> Response:
            return _answer(lambda: self._preview(body, rights_of(request)))

        @router.post("/propose")
        def propose(request: Request, body: Annotated[Any, Body()]) -> Response:
            return _answer(lambda: self._propose(body, rights_of(request)))

        return router

    def _preview(self, body: Any, rights: Rights) -> Json:
        made = self._make(_read(body), rights)
        files = [file.model_dump() for file in made.plan.files]
        answer: Json = {"title": made.plan.title, "files": files, "problems": made.problems}
        return answer | ({"warnings": list(made.plan.warnings)} if made.plan.warnings else {})

    def _propose(self, body: Any, rights: Rights) -> Json:
        asked = _read(body)
        made = self._make(asked, rights)
        if made.problems:
            raise RequestError(NOT_RIGHT + " ".join(made.problems))
        name = f"{asked.kind}-{asked.domain}-{asked.name}".replace("_", "-")
        change = Change(
            id=name, title=made.plan.title, body=made.plan.body, files=made.plan.files, base=made.base
        )
        return self.tool.propose(change).model_dump()

    def _make(self, asked: Asked, rights: Rights) -> _Made:
        if not rights.builds(asked.domain):
            raise NotAllowedError(f"You are not a builder in the domain {asked.domain}.")
        with self._busy, tempfile.TemporaryDirectory(prefix="portal-request-") as folder:
            copy = Path(folder)
            base = self.tool.base(copy)
            catalog = read_catalog(copy)
            platform = Platform(
                root=copy,
                # A builder may see every table of the company systems, also those that are already here.
                tables=catalog["tables"] if isinstance(asked, BringIn) else rights.tables(catalog["tables"]),
                owners=catalog["owners"],
                domains=[name for name in catalog["domains"] if rights.reads(name)],
                source_tables=lambda: self._source_tables(asked),
                writer=self._writer,
            )
            plan = self._plans[asked.kind](asked, platform)
            problems = checks.problems(copy, plan.files, catalog["problems"])
            problems = problems or api_checks.mistakes_in(copy, [file.path for file in plan.files], _today())
            return _Made(plan, without_hidden_names(problems, catalog, rights), base)

    def _source_tables(self, asked: Asked) -> Sequence[Json]:
        if self._databases is None:
            raise AwayError(NO_DATABASES)
        found, away = self._databases.ask()
        # Another database may be away: that only matters when it could have the table.
        if away and isinstance(asked, BringIn) and all(table["id"] != asked.source for table in found):
            raise AwayError(" ".join(away.values()))
        return found


def _today() -> date:
    return datetime.now(UTC).date()


def _read(body: Any) -> Asked:
    try:
        return REQUEST.validate_python(body)
    except ValidationError as error:
        first = error.errors()[0]
        if first["type"] == "value_error":
            raise RequestError(str(first["ctx"]["error"])) from None
        place = ".".join(str(part) for part in first["loc"][1:])
        raise RequestError(f"This request cannot be read: {place or 'kind'}: {first['msg']}.") from None


def _answer(work: Callable[[], Json]) -> Response:
    try:
        return JSONResponse(work())
    except (RequestError, ProposalError) as error:
        return JSONResponse({"error": str(error)}, 422)
    except AwayError as error:
        return JSONResponse({"error": str(error)}, 503)
