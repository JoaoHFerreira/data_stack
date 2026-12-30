"""Reads the files of analytics/apis, one per API, and says what is wrong with them.

`make -C api check-apis` and the program of api/ use it, and the portal before it proposes a new one
(give_data.py).
A mistake is a line for a person. The program does not start when there is one. So a file that nobody touched
must not become a mistake: of a version that has ended nothing is compared with the tables, which may be gone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from portal_server.api_files import APIS, PLACE, ApiFile, Version, parse
from portal_server.catalog import read_catalog
from portal_server.connections.query_engine import with_shared
from portal_server.pipelines import ReadError, read_yaml
from portal_server.questions import GoldTable, gold_table

WORDS = ("numbers", "split", "from", "to")
"""The parameters of every question. A column of the same name could not be asked."""
WRITTEN = "_gold_processed_at"

Json = dict[str, Any]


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


def mistakes_in(root: Path, paths: Sequence[str], today: date) -> list[str]:
    """Only about these files, such as `analytics/apis/shop/orders.yaml`."""
    chosen = [path.removeprefix(f"{APIS.as_posix()}/") for path in paths if path.startswith(APIS.as_posix())]
    if not chosen:
        return []
    return [each for each in read_apis(root, today)[1] if each.partition(": ")[0] in chosen]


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
