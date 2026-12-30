"""The APIs of analytics/apis, for the pages: what each one gives, its versions, and an example that works.

`make -C api check-apis` checks the files. Here a file only has to be readable: one that is not is named, and
the others stay.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from sqlglot.errors import SqlglotError

from portal_server.api_files import APIS, PLACE, ApiFile, Version, parse
from portal_server.connections import Json
from portal_server.numbers import columns_in
from portal_server.pipelines import Dataset, ReadError, read_yaml

CURRENCY = "currency"


def read_apis(root: Path, tables: Mapping[str, Json]) -> tuple[list[Json], list[str]]:
    """By title; and the files that cannot be read."""
    found, problems = [], []
    for path in sorted(path for path in (root / APIS).rglob("*") if path.is_file()):
        file = path.relative_to(root).as_posix()
        name = path.relative_to(root / APIS).as_posix().removesuffix(".yaml")
        try:
            found.append(_api(root, name, file, _content(path, name, file), tables))
        except ReadError as error:
            problems.append(str(error))
    return sorted(found, key=lambda api: api["title"]), problems


def _today() -> date:
    return datetime.now(UTC).date()


def _content(path: Path, name: str, file: str) -> ApiFile:
    if path.suffix != ".yaml" or not PLACE.fullmatch(name):
        raise ReadError(f"{file}: an API is <domain>/<name>.yaml, in lower case")
    content, mistakes = parse(read_yaml(path, file))
    if content is None:
        raise ReadError(f"{file}: {mistakes[0]}")
    return content


def _api(root: Path, name: str, file: str, content: ApiFile, tables: Mapping[str, Json]) -> Json:
    parts = content.table.split("/")
    if len(parts) != len(("layer", "domain", "table")):
        raise ReadError(f"{file}: table is not written as gold/<domain>/<table>")
    today, table_id = _today(), Dataset(*parts).id
    # The table of an API that has ended may be gone.
    table = tables.get(table_id, {})
    alive = content.alive(today)
    api: Json = {
        "id": f"api-{name.replace('/', '-')}",
        "name": name,
        "file": file,
        "title": content.title,
        "meaning": content.description,
        "owner": content.owner,
        "table": table_id,
        "path": content.table,
        "versions": [
            _version(version, table, today) for version in sorted(content.versions, key=_newest_first)
        ],
        **_columns(root, alive, table),
    }
    if content.stopped and alive:
        api["stopped"] = content.stopped
    if content.instead:
        api["instead"] = content.instead
    if alive and table:
        api["example"] = _example(name, min(alive, key=_newest_first), table)
    return api


def _newest_first(version: Version) -> int:
    return -version.version


def _version(version: Version, table: Json, today: date) -> Json:
    known = {number["name"]: number for number in table.get("numbers", [])}
    shown: Json = {
        "version": version.version,
        "numbers": [
            {key: known[name][key] for key in ("name", "title", "meaning", "unit")}
            if name in known
            else {"name": name, "title": name}
            for name in version.numbers
        ],
        "splitBy": list(version.split_by),
        "ended": version.has_ended(today),
    }
    if version.old_since and version.last_day:
        shown |= {"oldSince": version.old_since.isoformat(), "lastDay": version.last_day.isoformat()}
    return shown


def _columns(root: Path, versions: Sequence[Version], table: Json) -> Json:
    """The columns of the table that it needs: whoever changes one has to know."""
    files = {number["name"]: number["file"] for number in table.get("numbers", [])}
    used = [name for version in versions for name in version.split_by]
    unknown = False
    for name in dict.fromkeys(name for version in versions for name in version.numbers):
        try:
            used += columns_in(str(read_yaml(root / files[name], files[name])["formula"]))
        except (KeyError, TypeError, ReadError, SqlglotError):
            unknown = True
    return {"columns": list(dict.fromkeys(used)), **({"columnsUnknown": True} if unknown else {})}


def _example(name: str, version: Version, table: Json) -> str:
    """Every number, for each month and currency. Money needs one, and nobody knows which are there."""
    kinds = {column["name"]: column["stored"] for column in table["columns"]}
    days = [f"{column}:month" for column in version.split_by if kinds.get(column) == "date"]
    splits = [*days[:1], *(column for column in version.split_by if column == CURRENCY)]
    question = f"numbers={','.join(version.numbers)}" + (f"&split={','.join(splits)}" if splits else "")
    return f"/data/{name}/v{version.version}?{question}"
