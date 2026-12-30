"""What a person asks for, as data: no orchestrator, no engine and no code host has a name here.

The pages send it (`BringIn`, `BuildGold` and `GiveData` in portal/src/types.ts). What cannot be built is
refused here, with a sentence for the person. `bring_in.py`, `build_gold.py` and `give_data.py` make a `Plan`
of it, and the connection `code_host` checks the files and proposes them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from portal_server.connectors import FileChange, WritesPipelines

Json = dict[str, Any]
Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=60)]
"""Of a table or a folder of the lake."""
Text = Annotated[str, Field(min_length=1, max_length=500)]
Refresh = Literal["Every hour", "Every day", "Every week"]
Time = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
CANNOT_MASK = "No engine of the platform can mask a column yet. Leave it out, or keep it."


class RequestError(Exception):
    """This cannot be built. The message is for the person who asks."""


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class AskedColumn(_Request):
    name: str = Field(min_length=1, max_length=128)
    """As the database calls it."""
    keep: Literal["keep", "leave out", "mask"] = "keep"
    personal: bool = False
    meaning: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _can_be_done(self) -> AskedColumn:
        if self.keep == "mask":
            raise ValueError(CANNOT_MASK)
        return self


class AskedRule(_Request):
    kind: Literal["unique", "filled", "not-negative", "email"]
    column: str


class _Table(_Request):
    version: Literal[1]
    domain: Name
    name: Name
    meaning: Text
    """What one row is."""
    owner: Text


class BringIn(_Table):
    """Copy a table of a company system, and clean it."""

    kind: Literal["bring-in"]
    source: str
    """The id of the table in the catalog, such as `source-commerce-crm-addresses`."""
    refresh: Refresh
    ready_by: Time | None = Field(default=None, alias="readyBy")
    """In UTC, for `Every day`."""
    columns: tuple[AskedColumn, ...] = Field(min_length=1)
    """Every column of the table: one that is not here was not looked at, and the request is refused."""
    rules: tuple[AskedRule, ...] = ()


class AskedMeasure(_Request):
    operation: Literal["count", "sum", "average"]
    column: str | None = None
    """`<id of a table>.<column>`, as everywhere in a recipe."""


class AskedGroup(_Request):
    column: str
    by: Literal["day", "week", "month"] | None = None


class AskedFilter(_Request):
    column: str
    is_: Literal["is", "is not", "at least", "at most"] = Field(alias="is")
    value: str = Field(max_length=200)


class Recipe(_Request):
    base: str
    measures: tuple[AskedMeasure, ...] = Field(min_length=1, max_length=20)
    groups: tuple[AskedGroup, ...] = Field(default=(), max_length=10)
    filters: tuple[AskedFilter, ...] = Field(default=(), max_length=20)


class BuildGold(_Table):
    """One small table for a report, from clean tables."""

    kind: Literal["build-gold"]
    recipe: Recipe


class GiveData(_Table):
    """Let applications ask a gold table for its shared numbers: a new file of analytics/apis."""

    kind: Literal["give-data"]
    table: str
    """The id of the table in the catalog, such as `gold-commerce-daily-sales`."""
    title: Annotated[str, Field(min_length=1, max_length=100)]
    numbers: tuple[str, ...] = Field(min_length=1, max_length=20)
    split_by: tuple[str, ...] = Field(alias="splitBy", min_length=1, max_length=10)
    purpose: Text
    """What it is for. Only the reviewer needs it, so it is not in the file."""


@dataclass(frozen=True)
class Platform:
    """What a plan is made from. Nothing in it is changed."""

    root: Path
    """The files that a change starts from."""
    tables: Sequence[Json]
    """The catalog of these files: `read_catalog(root)["tables"]`."""
    owners: Sequence[str]
    domains: Sequence[str]
    source_tables: Callable[[], Sequence[Json]]
    """Every table of the company systems, with its columns, asked now. Fails with `AwayError`."""
    writer: WritesPipelines

    def check_place(self, asked: _Table, layers: Sequence[str]) -> None:
        """A request only adds: the table is new, and its owner and domain are known."""
        if asked.domain not in self.domains:
            raise RequestError(f"There is no domain {asked.domain}. Known: {', '.join(self.domains)}.")
        if asked.owner not in self.owners:
            raise RequestError(f"{asked.owner} is not a team yet. Known: {', '.join(self.owners)}.")
        taken = {table.get("path") for table in self.tables}
        if any(f"{layer}/{asked.domain}/{asked.name}" in taken for layer in layers):
            raise RequestError(f"{asked.domain} has a table {asked.name} already. Choose another name.")


@dataclass(frozen=True)
class Plan:
    """The new files of a request. They are not checked yet."""

    title: str
    body: str
    files: tuple[FileChange, ...]
    warnings: tuple[str, ...] = ()
    """What the person should know before it is sent. It can be sent all the same."""


def plain_name(name: str) -> str:
    """A name of a database as `Name`: `crm.addresses` is `addresses`. Empty when nothing is left."""
    last = re.sub(r"[^a-z0-9]+", "_", name.rsplit(".", 1)[-1].lower()).strip("_")
    return last if re.match(r"[a-z]", last) else ""
