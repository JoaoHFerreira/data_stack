"""What a file of analytics/apis may say. The portal shows it, and the program of api/ answers from it.

Whether it is right for its table is checked in api_checks.py, and what a version promises in api/
(promise.py).
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

APIS = Path("analytics/apis")
PLACE = re.compile(r"[a-z][a-z0-9_]*/[a-z][a-z0-9_]*")
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Names = Annotated[tuple[str, ...], Field(min_length=1)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Version(_Part):
    version: Annotated[int, Field(ge=1, strict=True)]
    numbers: Names
    split_by: Names
    old_since: date | None = None
    last_day: date | None = None

    @model_validator(mode="after")
    def _ends_after_it_was_announced(self) -> Self:
        if (self.old_since is None) != (self.last_day is None):
            raise ValueError("old_since and last_day belong together")
        if self.old_since and self.last_day and self.last_day <= self.old_since:
            raise ValueError("last_day must be after old_since")
        return self

    def has_ended(self, today: date) -> bool:
        return self.last_day is not None and self.last_day < today


class ApiFile(_Part):
    title: Text
    description: Text
    owner: Text
    table: Text
    instead: Text | None = None
    """What to use when the whole API ends: the name of another one."""
    stopped: Annotated[Text, Field(max_length=300)] | None = None
    """Why it gives no data for now. Each application gets this sentence."""
    versions: Annotated[tuple[Version, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _says_why(self) -> Self:
        # `stopped:` with nothing behind it would leave the API on.
        if "stopped" in self.model_fields_set and self.stopped is None:
            raise ValueError("stopped must say why, for the people who use the API")
        return self

    @property
    def newest(self) -> Version:
        return max(self.versions, key=lambda each: each.version)

    @property
    def last_day(self) -> date | None:
        """Of the API as a whole. No version goes on after the newest one."""
        return self.newest.last_day

    def alive(self, today: date) -> tuple[Version, ...]:
        return tuple(each for each in self.versions if not each.has_ended(today))


def parse(content: Any) -> tuple[ApiFile | None, list[str]]:
    if not isinstance(content, dict):
        return None, ["the file must have title, description, owner, table and versions"]
    try:
        return ApiFile.model_validate(content), []
    except ValidationError as error:
        return None, [_sentence(each["loc"], each["msg"]) for each in error.errors()]


def _sentence(place: tuple[int | str, ...], message: str) -> str:
    where = ".".join(map(str, place))
    return f"{where}: {message}" if where else message
