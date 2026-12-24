"""Make the tables of Trino's catalog the ones defined in Git.

    register_tables.py tables.json

tables.json holds definitions of analytics/tables by path: {"gold/commerce/daily_sales": {...}}.
Whoever reaches Trino reads every table in it, so one with a personal column is refused. So is a live
table: its files are Delta, and read as Parquet they would also give rows that were changed or deleted.
The chart `trino` makes it and runs this file as it is, so it uses the standard library only.

A table is only its columns and the folder of its files: creating, replacing or dropping one here
never touches a file of the lake. So the rule is simple, and running it again is safe: a table that
is not exactly as defined is dropped and created again, and one that is not defined is dropped.

Environment: TRINO_URL, and LAKE_<LAYER>_URI (ConfigMap lake-config) for every layer with a table.
Logs go to stderr, the result is one JSON line on stdout. Exit codes: 0 ok, 1 failed, 2 the
definitions or the environment are wrong and nothing was changed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CATALOG = "lake"
USER = "catalog-register"  # the only user that may change the catalog (access-control.json)
PATH = re.compile(r"(?P<layer>[a-z]+)/(?P<domain>[a-z][a-z0-9_]*)/(?P<table>[a-z][a-z0-9_]*)")
COLUMN = re.compile(r"[a-z_][a-z0-9_]*")
# The types of a definition; tools/check_tables.py uses them too.
TYPE_NAMES = ("varchar", "integer", "bigint", "double", "boolean", "date", "timestamp")
TYPE = re.compile("|".join(TYPE_NAMES) + r"|decimal\(\d+,\d+\)|array\(varchar\)")
START_TIMEOUT_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = 60
# The protocol asks to repeat a request that is answered with one of these.
RETRIED_STATUS_CODES = frozenset({429, 502, 503, 504})
RETRY_WAITS_SECONDS = (1, 2, 4)

log = logging.getLogger("register_tables")


class DefinitionError(Exception):
    """The definitions or the settings are wrong."""


class TrinoError(Exception):
    """Trino refused a statement or cannot be reached."""


@dataclass(frozen=True)
class Table:
    """A table as the catalog has to hold it."""

    schema: str
    name: str
    create: str

    @property
    def full_name(self) -> str:
        return f"{self.schema}.{self.name}"


def read_tables(definitions: Mapping[str, Any], environment: Mapping[str, str]) -> list[Table]:
    # An empty list would drop every table: a missing file must not look like a decision.
    if not definitions:
        raise DefinitionError("there are no definitions")
    return [_table(path, definition, environment) for path, definition in sorted(definitions.items())]


def _table(path: str, definition: Any, environment: Mapping[str, str]) -> Table:
    parts = PATH.fullmatch(path)
    if not parts:
        raise DefinitionError(f"{path}: expected <layer>/<domain>/<table>")
    variable = f"LAKE_{parts['layer'].upper()}_URI"
    if not environment.get(variable):
        raise DefinitionError(f"{path}: {variable} is not set")
    _refuse_personal(path, definition)
    _refuse_live(path, definition)
    location = f"{environment[variable]}/{parts['domain']}/{parts['table']}"
    schema = f"{parts['layer']}_{parts['domain']}"
    try:
        columns = ",\n".join(_column(column) for column in definition["columns"])
        comment = _text(definition["description"])
    except (KeyError, TypeError, ValueError) as error:
        raise DefinitionError(f"{path}: {type(error).__name__} {error}") from error
    if not columns:
        raise DefinitionError(f"{path}: no columns")
    # Written as SHOW CREATE TABLE answers, so that the two can be compared.
    create = (
        f'CREATE TABLE {CATALOG}.{schema}."{parts["table"]}" (\n{columns}\n)\nCOMMENT {comment}\n'
        f"WITH (\n   external_location = {_text(location)},\n   format = 'PARQUET'\n)"
    )
    return Table(schema, parts["table"], create)


def _refuse_personal(path: str, definition: Any) -> None:
    try:
        names = [str(column["name"]) for column in definition["columns"] if column.get("personal")]
    except (AttributeError, KeyError, TypeError) as error:
        raise DefinitionError(f"{path}: {type(error).__name__} {error}") from error
    if names:
        raise DefinitionError(f"{path}: personal columns may not be read with SQL: {', '.join(names)}")


def _refuse_live(path: str, definition: Any) -> None:
    if definition.get("live"):
        raise DefinitionError(f"{path}: a live table is Delta and may not be read as Parquet")


def _column(column: Mapping[str, str]) -> str:
    name, kind = column["name"], column["type"]
    if not COLUMN.fullmatch(name):
        raise ValueError(f"column name {name!r}")
    if not TYPE.fullmatch(kind):
        raise ValueError(f"column {name} has type {kind!r}")
    # The precision Trino gives a timestamp of the Hive connector.
    trino_type = "timestamp(3)" if kind == "timestamp" else kind.replace(",", ", ")
    return f'   "{name}" {trino_type} COMMENT {_text(column["description"])}'


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class Trino:
    """Trino's HTTP protocol: post a statement, then follow nextUri until it is gone."""

    def __init__(self, url: str) -> None:
        self._url = url.rstrip("/")

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while not self._is_ready():
            if time.monotonic() > deadline:
                raise TrinoError(f"{self._url} did not start in {START_TIMEOUT_SECONDS} s")
            time.sleep(2)

    def _is_ready(self) -> bool:
        try:
            return not self._send(f"{self._url}/v1/info")["starting"]
        except (OSError, ValueError):
            return False

    def query(self, statement: str) -> list[list[Any]]:
        rows: list[list[Any]] = []
        try:
            answer = self._send(f"{self._url}/v1/statement", statement.encode())
            rows += answer.get("data", [])
            while "nextUri" in answer:
                answer = self._send(answer["nextUri"])
                rows += answer.get("data", [])
        except OSError as error:
            raise TrinoError(f"{self._url}: {error}") from error
        if "error" in answer:
            raise TrinoError(answer["error"]["message"])
        return rows

    def _send(self, url: str, body: bytes | None = None) -> dict[str, Any]:
        for wait in RETRY_WAITS_SECONDS:
            try:
                return self._open(url, body)
            except urllib.error.HTTPError as error:
                if error.code not in RETRIED_STATUS_CODES:
                    raise
                time.sleep(wait)
        return self._open(url, body)

    @staticmethod
    def _open(url: str, body: bytes | None) -> dict[str, Any]:
        headers = {"X-Trino-User": USER, "X-Trino-Source": "register_tables"}
        request = urllib.request.Request(url, body, headers)
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return dict(json.load(response))


class Catalog:
    """The tables Trino knows. Only this script can change them, so all of them are ours."""

    def __init__(self, trino: Trino) -> None:
        self._trino = trino

    def make_equal_to(self, tables: list[Table]) -> dict[str, str]:
        """What was done with each table: created, replaced, unchanged or dropped."""
        found = {
            (schema, name)
            for schema, name in self._trino.query(
                f"SELECT table_schema, table_name FROM {CATALOG}.information_schema.tables "
                "WHERE table_schema <> 'information_schema'"
            )
        }
        for schema in sorted({table.schema for table in tables}):
            self._trino.query(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{schema}")
        actions = {table.full_name: self._put(table, (table.schema, table.name) in found) for table in tables}
        for schema, name in sorted(found - {(table.schema, table.name) for table in tables}):
            self._trino.query(f'DROP TABLE {CATALOG}.{schema}."{name}"')
            actions[f"{schema}.{name}"] = "dropped"
        self._drop_schemas_except({table.schema for table in tables})
        return actions

    def _put(self, table: Table, exists: bool) -> str:
        if exists:
            ((current,),) = self._trino.query(f'SHOW CREATE TABLE {CATALOG}.{table.schema}."{table.name}"')
            # Trino quotes a name only when it has to.
            if current.replace('"', "") == table.create.replace('"', ""):
                return "unchanged"
            self._trino.query(f'DROP TABLE {CATALOG}.{table.schema}."{table.name}"')
        self._trino.query(table.create)
        return "replaced" if exists else "created"

    def _drop_schemas_except(self, wanted: set[str]) -> None:
        for (schema,) in self._trino.query(f"SHOW SCHEMAS FROM {CATALOG}"):
            if schema not in wanted | {"information_schema"}:
                self._trino.query(f"DROP SCHEMA {CATALOG}.{schema}")

    def problem_reading(self, table: Table) -> str | None:
        """Why the files cannot be read with these columns, or None. A folder without files is empty."""
        columns = self._trino.query(f'SHOW COLUMNS FROM {CATALOG}.{table.schema}."{table.name}"')
        counts = ", ".join(f'count("{column[0]}")' for column in columns)
        try:
            self._trino.query(f'SELECT {counts} FROM {CATALOG}.{table.schema}."{table.name}"')
        except TrinoError as error:
            return str(error)
        return None


def register(definitions: Mapping[str, Any], environment: Mapping[str, str]) -> dict[str, Any]:
    tables = read_tables(definitions, environment)
    if not environment.get("TRINO_URL"):
        raise DefinitionError("TRINO_URL is not set")
    trino = Trino(environment["TRINO_URL"])
    trino.wait_until_ready()
    catalog = Catalog(trino)
    actions = catalog.make_equal_to(tables)
    unreadable = {}
    for table in tables:
        if problem := catalog.problem_reading(table):
            unreadable[table.full_name] = problem
            # Not a failure: after a type changes, the files have the old one until the gold job runs.
            log.warning("%s cannot be read yet: %s", table.full_name, problem)
    return {"status": "ok", "tables": actions, "unreadable": unreadable}


def main() -> int:
    parser = argparse.ArgumentParser(prog="register_tables.py")
    parser.add_argument("tables", type=Path, help="JSON file with the definitions by path")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    try:
        result = register(json.loads(arguments.tables.read_text()), os.environ)
    except (DefinitionError, OSError, ValueError) as error:
        result, code = {"status": "invalid", "error": str(error)}, 2
    except TrinoError as error:
        result, code = {"status": "error", "error": str(error)}, 1
    else:
        code = 0
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
