"""The tools that the portal can talk to: one module per tool, and what each kind of tool must answer.

A connector speaks about its tool and nothing else. It does not know our tables, the repository or the
pages: that is the work of portal_server/connections, one module per kind. So another tool of a kind is one
module here, and one line in connections/known.py. tests/test_connectors.py asks the same of every
connector.

- `connect(settings)` returns None when nobody has given the address of the tool. The top of the module
  describes the settings.
- A tool that cannot be read raises `AwayError`.
- One connection per kind, and any number of databases (`oltp`).
- Every request has a time limit, and a password goes to one address only: no redirect is followed.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict
from starlette.requests import Request


class AwayError(Exception):
    """The tool cannot be read now. The message is for a person, without an address or a password."""


class Tool(Protocol):
    title: str
    """Its name for a person, such as Airflow: "Open in ..."."""


class _Record(BaseModel):
    """A wrong name or state is a mistake in the connector, found where it is made."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------ orchestrator
RunState = Literal["waiting", "running", "done", "failed"]
StepState = Literal["waiting", "running", "done", "failed", "blocked", "retry", "skipped"]


class Run(_Record):
    """Times are ISO; None when it has not happened."""

    state: RunState
    started: str | None = None
    ended: str | None = None


class Step(_Record):
    name: str
    state: StepState
    """`blocked`: a step before it failed. `retry`: it failed, and waits to try again."""
    started: str | None = None
    ended: str | None = None
    tries: int = 0
    allowed: int = 1


class Pipeline(_Record):
    id: str
    paused: bool = False
    run: Run | None = None
    """The last run."""
    before: RunState | None = None
    """How the run before ended, when the last one has not ended."""
    steps: tuple[Step, ...] = ()
    """The steps of the last run, as far as they were read."""
    next: str | None = None
    late: str | None = None
    """When a run should have started."""
    unknown: str | None = None
    """Why its runs are not known, in words."""


class Orchestrator(Tool, Protocol):
    def pipelines(self, first: Collection[str]) -> list[Pipeline]:
        """All of them, and the ones in `first` also when the tool does not know them. When there are too many
        to read their runs, `first` goes first, and the others say so in `unknown`."""


# What a job leaves open, because only the one who starts it knows. A job of a `PipelineStep` holds these
# texts, such as `${lake.bronze}/commerce/orders`, and the connector puts there what its tool understands.
PLACES = (
    "${lake.bronze}",
    "${lake.silver}",
    "${lake.gold}",
    "${lake.quarantine}",
    "${lake.quality}",
    "${lake.runs}",
    "${run.id}",
    "${run.time}",
)


class FileChange(_Record):
    """A new file of the repository. A request never changes one that exists."""

    path: str
    """From the root of the repository, with `/`."""
    content: str


class Secret(_Record):
    """Where a step finds a password: never the password itself."""

    name: str
    key: str
    variable: str
    """The environment variable in which the job expects it."""


class PipelineStep(_Record):
    name: str
    image: str
    """One that this repository builds, without registry and version: `duckdb-bronze`."""
    job: Mapping[str, Any]
    """As processors/*_JOB_SPEC.md describe it, with `PLACES`."""
    after: tuple[str, ...] = ()
    secret: Secret | None = None


class PipelineSpec(_Record):
    """A pipeline without a word about the tool that runs it. It starts at a time, or when tables are new."""

    domain: str
    name: str
    description: str
    owner: str
    schedule: str | None = None
    """A cron line, in UTC."""
    after_tables: tuple[str, ...] = ()
    """In place of `schedule`: run when each of these was written again, such as `silver/commerce/orders`."""
    steps: tuple[PipelineStep, ...]


class WritesPipelines(Protocol):
    """An ability of an orchestrator. It needs the files of the repository, and not the running tool."""

    def write(self, pipeline: PipelineSpec) -> list[FileChange]: ...


# ------------------------------------------------------------------ dataviz
class Dataviz(Tool, Protocol):
    def links(self, names: Collection[str]) -> Mapping[str, str | None]:
        """The address of each dashboard for the browser of a person. None: the tool does not have it."""


# ------------------------------------------------------------------ oltp
CONNECT_SECONDS = 3
QUERY_SECONDS = 3


@dataclass(frozen=True)
class Address:
    """Where a database is, and the user that may see its names."""

    host: str
    port: int | None
    database: str
    user: str
    password: str = field(repr=False)
    ca: str | None = None
    """A file: only when it vouches for the server."""


ShownAs = Literal["text", "number", "date"]


class SourceColumn(_Record):
    name: str
    stored: str
    """The type, as the database calls it."""
    shown: ShownAs
    comment: str = ""
    key: bool = False


class SourceTable(_Record):
    name: str
    """As the database calls it: with the schema when it has schemas."""
    comment: str = ""
    columns: tuple[SourceColumn, ...] = ()


class Oltp(Tool, Protocol):
    address: Address

    def tables(self) -> list[SourceTable]:
        """Names and types only: never a row, a number of rows, a size or a default value."""


# ------------------------------------------------------------------ query engine
CATALOG = "lake"
"""The first word of a table in SQL: `lake.gold_shop.sales` is the folder `gold/shop/sales`."""
STARTING = "The query engine is still starting. Try again in a minute."
TOO_SLOW = "This takes too long, so it was stopped. Choose fewer rows with a filter."
TOO_MUCH = "This reads too much data, so it was stopped."
TOO_MANY = "Many people are asking now. Try again in a moment."
NOT_THERE = "The query engine does not have this table yet."
NO_REASON = "The query engine cannot answer this now. The log of the portal says why."


class Query(Protocol):
    """A query that was started. The one who asks decides how long to wait, and cancels it."""

    @property
    def sql(self) -> str:
        """As the engine was asked it."""

    @property
    def rows(self) -> Sequence[Sequence[Any]]:
        """What has arrived. A date is a text such as 2026-05-31; a decimal keeps all its digits."""

    @property
    def is_running(self) -> bool: ...

    def advance(self) -> None:
        """Waits for more, about a second at most."""

    def cancel(self) -> None:
        """Does nothing when it has ended. Never fails."""


class QueryEngine(Tool, Protocol):
    def registered(self) -> Query:
        """The tables that can be asked, one row per column: schema, table, column."""

    def start(self, sql: str) -> Query:
        """`sql` is one SELECT of portal_server/questions.py, as Trino writes it. Another engine
        gets it translated by its connector."""


# ------------------------------------------------------------------ monitoring
Measure = Literal[
    "run_failed",
    "run_overdue_seconds",
    "change_delay_seconds",
    "changes_waiting",
    "reader_running",
    "log_kept_bytes",
]
"""The first two are about a pipeline. Then the program that writes a live table, the one that reads the
changes from a database, and how much of its log that database keeps."""


class Reading(_Record):
    measure: Measure
    value: float
    labels: Mapping[str, str]
    """What it is about: `pipeline`, `applier`, `table`, `connector`, `server`."""


class FiringAlert(_Record):
    name: str
    severity: str
    since: str
    summary: str
    runbook: str
    labels: Mapping[str, str]
    """As in a reading, and what else the tool says."""


class Health(_Record):
    working: frozenset[str]
    """The names of the alerts that are being checked: about any other, no alert says nothing."""
    alerts: tuple[FiringAlert, ...]
    readings: tuple[Reading, ...]


class DashboardLink(_Record):
    title: str
    link: str


class Monitoring(Tool, Protocol):
    dashboards: DashboardLink | None
    """Where a person sees more."""

    def look(self) -> Health:
        """What is broken now, and what is known at all."""


# ------------------------------------------------------------------ code host
class Change(_Record):
    """New files, for a person to look at and accept."""

    id: str
    """Small letters, digits and `-`: the name of the branch comes from it."""
    title: str
    body: str
    """What, why and what to look at, in Markdown."""
    files: tuple[FileChange, ...]
    base: str
    """The version that `CodeHost.base` gave: the files were checked against it."""


Checks = Literal["running", "passed", "failed"]


class Proposal(_Record):
    id: str
    title: str
    state: Literal["waiting", "accepted", "refused"]
    where: str
    """Where a person finds it, such as the name of a branch."""
    sent: str
    """ISO time."""
    files: tuple[str, ...] = ()
    checks: Checks | None = None
    """What its automatic checks say while it waits. None: they did not start, or nobody can see them."""
    link: str | None = None
    """An address for the browser of a person. None: it has none."""


class CodeHost(Tool, Protocol):
    def base(self, folder: Path) -> str:
        """Puts the files that a change starts from in this empty folder. The answer names their version."""

    def propose(self, change: Change) -> Proposal:
        """Only new files, and never on the main branch. `ProposalError`: it cannot be made."""

    def proposals(self) -> list[Proposal]:
        """The ones that this portal made, the newest first."""


class ProposalError(Exception):
    """The change cannot be proposed. The message is for a person."""


# ------------------------------------------------------------------ sign-in
class Person(_Record):
    """Nothing else is known about somebody, and no e-mail address."""

    id: str
    """The same on each visit, and only the provider knows whose it is."""
    name: str
    """Empty: the provider gives none."""


class SignIn(Tool, Protocol):
    """Somebody proves elsewhere who they are. `request.session` belongs to one browser, on this server."""

    async def start(self, request: Request, back: str) -> str:
        """The address where the person signs in. From there the browser comes to `back`."""

    async def finish(self, request: Request) -> Person:
        """Checks what the browser brings back. `SignInError`: it proves nothing."""


class SignInError(Exception):
    """Nobody is signed in. The message is for a person, and has no words of the provider."""
