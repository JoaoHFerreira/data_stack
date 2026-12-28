"""The checks on live tables, from the files of quality/: which tables have some, and what they ask.

dbt runs them each night beside the change stream. They never stop or change a table, so they have words
of their own. A table that is not in quality/tables has no checks, and the portal says so. The files are only
read here: dbt is not needed, and nothing of them is executed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from portal_server.pipelines import Jobs, ReadError, read_jobs, read_yaml
from portal_server.words import rule_text, title_of

TABLES, QUERIES = "quality/tables", "quality/checks"
PLACE = re.compile(r"\{\{\s*env_var\('LAKE_SILVER_URI'\)\s*\}\}/(.+)")
CONFIG = re.compile(r"\{\{\s*config\((.*?)\)\s*\}\}", re.S)
SOURCE = re.compile(r"\bsource\(\s*[\"']([^\"']+)[\"']\s*,\s*[\"']([^\"']+)[\"']\s*\)")
ACTIONS = {
    "fail": "If not, the nightly check reports an error; the table stays as it is",
    "warn": "If not, the row is counted; the table stays as it is",
}
ABOUT_A_TEST = {"arguments", "config", "name", "description"}
"""What dbt allows beside the arguments, when these are written without `arguments:`."""
UNREADABLE = (KeyError, TypeError, ValueError, AttributeError, SyntaxError, OSError)

Rule = dict[str, Any]


def jobs_with_checks(root: Path) -> Jobs:
    """`read_jobs`, and the live tables with their checks. A mistake in those files hides no table,
    but any of the files can be about any of the tables: then no live table says that nothing checks it."""
    jobs = read_jobs(root)
    try:
        rules = read_live_checks(root)
    except ReadError as error:
        jobs.problems.append(str(error))
        jobs.found = [replace(job, rules_unread=job.follows_changes) for job in jobs.found]
        return jobs
    jobs.found = [
        replace(job, rules=tuple(rules.get(f"{job.target.domain}/{job.target.name}", ())))
        if job.follows_changes
        else job
        for job in jobs.found
    ]
    return jobs


def read_live_checks(root: Path) -> dict[str, list[Rule]]:
    """`operations/shipments` -> its rules, as a job of silver writes them, each with `otherwise`."""
    places: dict[str, str] = {}
    rules: dict[str, list[Rule]] = {}
    for path in sorted((root / TABLES).glob("*.yml")):
        name = path.relative_to(root).as_posix()
        content = read_yaml(path, name)
        try:
            for table, place, found in _tables(content):
                places[table] = place
                rules[place] = found
        except UNREADABLE as error:
            raise ReadError(f"{name}: {type(error).__name__}: {error}") from error
    for path in sorted((root / QUERIES).rglob("*.sql")):
        try:
            table, rule = _query(path)
            rules[places[table]].append(rule)
        except UNREADABLE as error:
            name = path.relative_to(root).as_posix()
            raise ReadError(f"{name}: {type(error).__name__}: {error}") from error
    return rules


def _tables(content: dict[str, Any]) -> Iterator[tuple[str, str, list[Rule]]]:
    for source in content["sources"]:
        for table in source["tables"]:
            place = PLACE.fullmatch(table["config"]["meta"]["delta_table_path"])
            if place is None:
                raise ValueError(f"the path of {table['name']} does not start with LAKE_SILVER_URI")
            rules = [
                _ready_made(column["name"], test)
                for column in table.get("columns", [])
                for test in column.get("data_tests", [])
            ]
            yield f"{source['name']}.{table['name']}", place[1], rules


def _ready_made(column: str, test: str | dict[str, Any]) -> Rule:
    """A test of dbt about one column: its name, or its name with settings."""
    written: dict[str, Any] = {test: {}} if isinstance(test, str) else test
    ((kind, settings),) = written.items()
    arguments = {name: value for name, value in settings.items() if name not in ABOUT_A_TEST}
    rule = {**arguments, **settings.get("arguments", {}), "type": kind, "columns": [column]}
    rule_text(rule)  # a rule that cannot be shown is a mistake in this file, and not one of the page
    return _with_action(rule, settings.get("config", {}).get("severity"))


def _query(path: Path) -> tuple[str, Rule]:
    """A rule over several tables. The runner stores its result under the name of the file."""
    text = path.read_text()
    config = CONFIG.search(text)
    settings = _settings(config[1]) if config else {}
    meta = settings.get("meta", {})
    tables = {".".join(pair) for pair in SOURCE.findall(text)}
    table = tables.pop() if len(tables) == 1 else meta["about"]
    rule = {"type": "query", "name": path.stem, "text": meta.get("text", title_of(path.stem))}
    if "reason" in meta:
        rule["reason"] = meta["reason"]
    return table, _with_action(rule, settings.get("severity"))


def _settings(arguments: str) -> dict[str, Any]:
    """`severity="warn", meta={...}` as values. Only literals: anything else is a ValueError."""
    call = ast.parse(f"config({arguments})", mode="eval").body
    if not isinstance(call, ast.Call):
        raise TypeError("config(...) is not readable")
    return {str(item.arg): ast.literal_eval(item.value) for item in call.keywords}


def _with_action(rule: Rule, severity: str | None) -> Rule:
    """dbt makes an error of a broken rule unless it says otherwise."""
    action = "warn" if str(severity or "error").lower() == "warn" else "fail"
    return {**rule, "action": action, "otherwise": ACTIONS[action]}
