"""A version is a promise: what `main` has in it stays, with the same name and type, until its last day.
After that day it stays as it was, so that its address never means something else.

It compares the files of this copy with those of another commit. A commit that cannot be read is an error
and never "no mistake": in CI only a part of the history is there.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml
from portal_server.api_files import APIS, ApiFile, Version, parse
from portal_server.numbers import METRICS

DAYS = 90
"""So long an old version goes on after somebody has announced its end."""
Read = Callable[[str], str | None]
"""The text of a file of the repository, by its path. None: it is not there."""


class CompareError(Exception):
    """There is nothing to compare with, so nobody knows whether a promise is kept."""


@dataclass(frozen=True)
class Form:
    """What an application relies on."""

    version: Version
    table: str
    kinds: Mapping[str, str]
    """The unit of each number, and the type of each split."""


@dataclass(frozen=True)
class Released:
    files: Mapping[str, ApiFile]
    forms: Mapping[tuple[str, int], Form]
    """Of the versions that have not ended. The tables of the others may be gone."""


def of_commit(root: Path, commit: str, today: date) -> Released:
    there = set(_git(root, "ls-tree", "-r", "--name-only", commit, "--", "analytics/").splitlines())

    def read(path: str) -> str | None:
        return _git(root, "show", f"{commit}:{path}") if path in there else None

    return _released(sorted(there), read, today)


def of_files(root: Path, today: date) -> Released:
    def read(path: str) -> str | None:
        file = root / path
        return file.read_text(encoding="utf-8") if file.is_file() else None

    paths = [path for folder in (APIS, METRICS) for path in (root / folder).glob("*/*.yaml")]
    return _released([path.relative_to(root).as_posix() for path in paths], read, today)


def _git(root: Path, *command: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *command], capture_output=True, text=True, check=False)
    if done.returncode:
        raise CompareError(f"git {command[0]}: {done.stderr.strip()}")
    return done.stdout


def _released(paths: Sequence[str], read: Read, today: date) -> Released:
    files: dict[str, ApiFile] = {}
    forms: dict[tuple[str, int], Form] = {}
    units = _units([path for path in paths if path.startswith(f"{METRICS.as_posix()}/")], read)
    for path in [path for path in paths if path.startswith(f"{APIS.as_posix()}/")]:
        file, _ = parse(_content(read(path)))
        if file is None:
            raise CompareError(f"{path} cannot be read")
        name = Path(path).relative_to(APIS).with_suffix("").as_posix()
        files[name] = file
        if alive := file.alive(today):
            kinds = _kinds(file.table, alive, path, units, read)
            forms |= {(name, each.version): Form(each, file.table, kinds) for each in alive}
    return Released(files, forms)


def _content(text: str | None) -> Any:
    try:
        return yaml.safe_load(text or "")
    except yaml.YAMLError:
        return None


def _kinds(
    gold: str, versions: Sequence[Version], path: str, units: Mapping[str, str], read: Read
) -> dict[str, str]:
    table = _content(read(f"analytics/tables/{gold}.yaml")) or {}
    known = {**{column["name"]: str(column["type"]) for column in table.get("columns", [])}, **units}
    names = {name for version in versions for name in (*version.numbers, *version.split_by)}
    if unknown := sorted(names - set(known)):
        raise CompareError(f"{path}: nothing says what {', '.join(unknown)} is")
    return {name: known[name] for name in names}


def _units(paths: Iterable[str], read: Read) -> dict[str, str]:
    """The unit of each shared number. Their names are unique, also between domains."""
    numbers = {Path(path).stem: _content(read(path)) or {} for path in paths}
    return {name: str(content["unit"]) for name, content in numbers.items() if "unit" in content}


def broken(before: Released, now: Released, today: date) -> Iterator[str]:
    """What an application that uses the APIs of `before` would lose."""
    for name, file in before.files.items():
        new = now.files.get(name)
        versions = {each.version: each for each in new.versions} if new else {}
        for old in file.versions:
            key = (name, old.version)
            found = _version(old, versions.get(old.version), before.forms.get(key), now.forms.get(key), today)
            yield from (f"{name} version {old.version}: {message}" for message in found)
    for name, file in now.files.items():
        yield from (f"{name}: {message}" for message in _instead(before.files.get(name), file, now, today))


def _version(
    old: Version, new: Version | None, was: Form | None, form: Form | None, today: date
) -> Iterator[str]:
    if new is None:
        yield "is gone. Also after its last day it stays: its address must never mean something else"
    elif was is None:
        if new != old:
            yield f"ended on {old.last_day}, so it stays as it was. Make a new version"
    elif form is None:
        # It would have ended already, so there is nothing more to compare.
        yield from _end(old.last_day, new.last_day, today)
    else:
        yield from _changes(was, form, today)


def _instead(old: ApiFile | None, new: ApiFile, now: Released, today: date) -> Iterator[str]:
    """Only when somebody changes it: later the other API may end too, and that is no mistake of this file."""
    if new.instead is None or new.last_day is None:
        return
    if old and (old.instead, old.last_day) == (new.instead, new.last_day):
        return
    target = now.files.get(new.instead)
    if target and target.last_day and target.last_day <= max(new.last_day, today - timedelta(days=1)):
        yield f"instead: {new.instead} ends on {target.last_day}, which is not later than this API"


def _changes(old: Form, new: Form, today: date) -> Iterator[str]:
    if new.table != old.table:
        yield f"its table is not {old.table} any more"
    for name in (*old.version.numbers, *old.version.split_by):
        if name not in (*new.version.numbers, *new.version.split_by):
            yield f"{name} is gone. Make a new version, and give this one a last_day"
        elif new.kinds.get(name) != old.kinds.get(name):
            yield f"{name} was {old.kinds.get(name)} and is now {new.kinds.get(name)}"
    yield from _end(old.version.last_day, new.version.last_day, today)


def _end(old: date | None, new: date | None, today: date) -> Iterator[str]:
    if new is None or new == old:
        return
    if old is not None and new < old:
        yield f"its last day was {old} and cannot be earlier"
    elif old is None and new < today + timedelta(days=DAYS):
        yield f"its last_day must be {today + timedelta(days=DAYS)} or later: {DAYS} days from now"
