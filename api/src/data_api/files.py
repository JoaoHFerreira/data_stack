"""The files of analytics/apis: one per API. The check of CI and the program use this same reading.

A mistake is a line for a person. The program does not start when there is one. So a file that nobody touched
must not become a mistake: of a version that has ended nothing is compared with the tables, which may be gone.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Self

from portal_server.catalog import read_catalog
from portal_server.connections.query_engine import with_shared
from portal_server.pipelines import ReadError, read_yaml
from portal_server.questions import GoldTable, gold_table
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

APIS = Path("analytics/apis")
PLACE = re.compile(r"[a-z][a-z0-9_]*/[a-z][a-z0-9_]*")
WORDS = ("numbers", "split", "from", "to")
"""The parameters of every question. A column of the same name could not be asked."""
WRITTEN = "_gold_processed_at"

Json = dict[str, Any]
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


@dataclass(frozen=True)
class Api:
    name: str
    """`commerce/sales`"""
    file: ApiFile
    gold: GoldTable | None = None
    """None when every version has ended."""
    tells_when: bool = False
    """The table has the time at which it was written."""

    @property
    def table(self) -> GoldTable:
        if self.gold is None:
            raise ValueError(f"{self.name} has ended")
        return self.gold

    def version(self, number: str) -> Version | None:
        """As text: "01" would be a second address for the same version."""
        return next((each for each in self.file.versions if str(each.version) == number), None)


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


def read_apis(root: Path, today: date) -> tuple[dict[str, Api], list[str]]:
    """Every API by its name, and what is wrong with the files."""
    apis: dict[str, Api] = {}
    files: dict[str, ApiFile] = {}
    mistakes: list[str] = []
    paths = sorted(path for path in (root / APIS).rglob("*") if path.is_file())
    tables = read_catalog(root)["tables"] if paths else []
    for path in paths:
        name = path.relative_to(root / APIS).as_posix()
        file, found = _file(path, name)
        if file:
            files[name.removesuffix(".yaml")] = file
            api, found = _read(root, name.removesuffix(".yaml"), file, tables, today)
            if api:
                apis[api.name] = api
        mistakes += [f"{name}: {message}" for message in found]
    for name, file in files.items():
        if why := _wrong_way(name, files):
            mistakes.append(f"{name}.yaml: instead: {file.instead} {why}")
            apis.pop(name, None)
    return apis, mistakes


def _wrong_way(name: str, files: Mapping[str, ApiFile]) -> str | None:
    """Also an API that has ended is a way: its own answer names the next. So time makes no mistake here."""
    first = files[name].instead
    if first is None:
        return None
    if first == name:
        return "is this API itself"
    if first not in files:
        return "is not an API"
    seen, target = {name}, files[first].instead
    while target and target in files and target not in seen:
        seen.add(target)
        target = files[target].instead
    # Another circle on the way is named in the files that are in it.
    return "leads back to this API" if target == name else None


def _file(path: Path, name: str) -> tuple[ApiFile | None, list[str]]:
    if path.suffix != ".yaml" or not PLACE.fullmatch(name.removesuffix(".yaml")):
        return None, ["an API is <domain>/<name>.yaml, in lower case"]
    try:
        content = read_yaml(path, name)
    except ReadError as error:
        return None, [str(error).removeprefix(f"{name}: ")]
    return parse(content)


def _read(
    root: Path, name: str, file: ApiFile, tables: list[Json], today: date
) -> tuple[Api | None, list[str]]:
    mistakes = [*_versions(file)]
    if not file.alive(today):
        return None if mistakes else Api(name, file), mistakes
    table = next((each for each in tables if each.get("path") == file.table), None)
    gold = gold_table(table) if table else None
    if table is None or gold is None:
        why_not = f"table {file.table} is not a described gold table, such as gold/commerce/daily_sales"
        return None, [*mistakes, why_not]
    gold, refused = with_shared(root, gold, table)
    why = {each["title"]: each["why"] for each in refused}
    known = {number["name"]: why.get(number["title"], "") for number in table.get("numbers", [])}
    tells = any(column["name"] == WRITTEN for column in table["columns"])
    owners = {each["owner"] for each in tables if each["owner"]}
    if file.owner not in owners:
        mistakes.append(f"owner {file.owner} is not known; the owners are {', '.join(sorted(owners))}")
    mistakes += _table_mistakes(file.alive(today), gold, known)
    return None if mistakes else Api(name, file, gold, tells), mistakes


def _versions(file: ApiFile) -> Iterator[str]:
    numbers = [each.version for each in file.versions]
    if len(set(numbers)) != len(numbers):
        yield "a version is there twice"
    end = file.last_day
    if file.instead and not end:
        yield "instead is only for an API that ends: its newest version has no last_day"
    for version in file.versions:
        if end and (version.last_day is None or version.last_day > end):
            yield f"version {version.version} goes on after the newest one, which ends on {end}"


def _table_mistakes(
    versions: tuple[Version, ...], table: GoldTable, known: Mapping[str, str]
) -> Iterator[str]:
    for version in versions:
        for message in (*_twice(version), *_numbers(version, table, known), *_splits(version, table)):
            yield f"version {version.version}: {message}"


def _twice(version: Version) -> Iterator[str]:
    for names in (version.numbers, version.split_by):
        twice = [name for name, times in Counter(names).items() if times > 1]
        yield from (f"{name} is there twice" for name in twice)


def _numbers(version: Version, table: GoldTable, known: Mapping[str, str]) -> Iterator[str]:
    for name in version.numbers:
        if name in table.shared:
            continue
        if name in known:
            yield f"{name} cannot be asked: {known[name]}"
        else:
            yield f"{name} is not a shared number of this table; they are {', '.join(known) or 'none'}"


def _splits(version: Version, table: GoldTable) -> Iterator[str]:
    shared = [table.shared[name] for name in version.numbers if name in table.shared]
    has_money = any(table.is_money(number.name) for number in shared)
    for name in version.split_by:
        if name in WORDS:
            yield f"{name} is a word of the address, so a column cannot have it"
        elif name not in table.splits:
            yield f"{name} is not a name or a date of the table that may be shown"
        elif wrong := [number.name for number in shared if name not in number.split_by]:
            yield f"{', '.join(wrong)} may not be split by {name}"
    dates = [name for name in version.split_by if table.splits.get(name) == "date"]
    if len(dates) > 1:
        yield f"{' and '.join(dates)} are dates: from and to need one"
    if has_money and "currency" not in version.split_by:
        yield "money must have currency in split_by: two currencies are never added up"
