"""An API that a person described, as the file that makes it (api/README.md, "An API is one file").

It gives only shared numbers of a gold table, so nobody writes a formula here. `api_checks.py` checks what the
file says, as in CI. This module refuses what a person should hear before that, and tells the reviewer what
only a person can judge.
"""

from __future__ import annotations

from collections.abc import Sequence

import yaml

from portal_server.api_files import APIS
from portal_server.clean_tables import as_written
from portal_server.connectors import FileChange
from portal_server.questions import gold_table
from portal_server.requests import GiveData, Json, Plan, Platform, RequestError

FINE = (
    "The answer can be as fine as one row of the table, or one id. "
    "On a quiet day that can be one order of one customer."
)


def plan(asked: GiveData, platform: Platform) -> Plan:
    """One new file. Nothing is written or checked here."""
    platform.check_place(asked, ())
    table = _table(asked, platform)
    numbers = _numbers(asked, table)
    name = f"{asked.domain}/{asked.name}"
    path = f"{APIS.as_posix()}/{name}.yaml"
    # Also of an API that has ended: its address must never mean something else.
    if (platform.root / path).exists():
        raise RequestError(f"There is an API {name} already, or there was one. Choose another name.")
    fine = _is_fine(asked, table)
    return Plan(
        title=f"New API: {_line(asked.title)}",
        body=_body(asked, name, table, numbers, fine),
        files=(FileChange(path=path, content=_file(asked, name, table)),),
        warnings=(FINE,) if fine else (),
    )


def _table(asked: GiveData, platform: Platform) -> Json:
    table = next((table for table in platform.tables if table["id"] == asked.table), None)
    if table is None or gold_table(table) is None:
        raise RequestError(f"{as_written(asked.table)} is not a gold table that somebody described.")
    domain = table["path"].split("/")[1]
    if domain != asked.domain:
        raise RequestError(f"This table is of the domain {domain}, so its API is too, not of {asked.domain}.")
    return table


def _numbers(asked: GiveData, table: Json) -> list[Json]:
    known = {number["name"]: number for number in table.get("numbers", [])}
    if unknown := [name for name in asked.numbers if name not in known]:
        raise RequestError(f"{as_written(unknown[0])} is not a shared number of {table['title']}.")
    return [known[name] for name in asked.numbers]


def _is_fine(asked: GiveData, table: Json) -> bool:
    keys = {column["name"] for column in table["columns"] if column.get("key")}
    return keys <= set(asked.split_by) or any(name.endswith("_id") for name in asked.split_by)


def _line(text: str) -> str:
    return " ".join(text.split())


def _file(asked: GiveData, name: str, table: Json) -> str:
    content = {
        "title": _line(asked.title),
        "description": _line(asked.meaning),
        "owner": asked.owner,
        "table": table["path"],
        "versions": [{"version": 1, "numbers": list(asked.numbers), "split_by": list(asked.split_by)}],
    }
    head = f"# Numbers for applications, at /data/{name}/v1. Format: api/README.md.\n"
    # None: a list of plain names stays on one line, as in the files that people write.
    return head + yaml.safe_dump(
        content, sort_keys=False, allow_unicode=True, width=110, default_flow_style=None
    )


BODY = """## What

A new API `{name}`, asked for in the data portal. Its title: {title}. Its meaning: {meaning}

It gives numbers of `{table}`:

{numbers}

An application can split them by, and limit them to one value of: {splits}.

**Look at this before you accept it**

- **It is a promise.** Once it is on `main`, its name, numbers and splits stay for at least 90 days after
  somebody announces their end.
- **Small groups.** {small} Decide whether {splits} together are coarse enough for every application.
- **The words** become public with this repository: no name of a person or a customer.

It answers only on the computer where somebody starts it, and there are no keys yet.
Accepting it opens nothing to others.

## Why

What it is for, in the words of who asked: {purpose}

{owner} owns it, and answers for it.

## Reference docs

- `api/README.md`: what a file says, how it ends, and how it is stopped.
- `docs/detailed-todo/data-api.md`: the design, and what is not built yet.
- `docs/business-rules.md`: what the numbers mean.
"""


def _body(asked: GiveData, name: str, table: Json, numbers: Sequence[Json], fine: bool) -> str:
    return BODY.format(
        name=name,
        title=as_written(asked.title),
        meaning=as_written(asked.meaning),
        table=table["path"],
        numbers="\n".join(f"- {as_written(each['title'])} (`{each['name']}`)" for each in numbers),
        splits=", ".join(as_written(column) for column in asked.split_by),
        small=FINE if fine else "The portal cannot count how many orders are behind one row of the answer.",
        purpose=as_written(asked.purpose),
        owner=as_written(asked.owner),
    )
