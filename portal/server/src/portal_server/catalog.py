"""The catalog of the portal: every table, what it means, and how it is made.

Three kinds of files of the repository are put together:

- the pipelines say which tables exist, where they come from, and which rules they follow;
- analytics/tables says what a table and its columns mean, who owns it, and what is personal;
- docs/business-rules.md says what the words mean.

numbers.py adds the numbers of analytics/metrics, dashboards.py who shows a table, and apis.py the APIs.

The names of the keys are those of `Table` in portal/src/types.ts.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from portal_server.apis import read_apis
from portal_server.dashboards import read_dashboards
from portal_server.live_checks import jobs_with_checks
from portal_server.numbers import add_numbers
from portal_server.pipelines import Dataset, Job, ReadError, SourceTable, read_yaml, source_system
from portal_server.words import action_text, reason, rule_text, schedule_text, title_of

DEFINITIONS = Path("analytics/tables")
BUSINESS_RULES = Path("docs/business-rules.md")
DECIDED = "Decided by the owner"
LAYERS = ("source", "bronze", "silver", "gold")
SHOWN_AS = {"date": "date", "timestamp": "date", "integer": "number", "bigint": "number", "double": "number"}

Json = dict[str, Any]


def read_catalog(root: Path) -> Json:
    if not (root / "airflow/dags/domains").is_dir():
        raise ReadError(f"{root} is not a copy of the repository: it has no airflow/dags/domains")
    jobs = jobs_with_checks(root)
    definitions, problems = _definitions(root)
    tables: dict[str, Json] = {}
    for job in jobs.found:
        for source in job.sources:
            tables.setdefault(source.id, source_table(source))
        if job.target.id in tables:
            problems.append(f"{job.file}: {_path(job.target)} is written by two jobs")
            continue
        definition = definitions.pop(_path(job.target), None)
        problems += _live_problems(job, definition)
        tables[job.target.id] = _table(job, definition)
    problems += [f"{DEFINITIONS}/{path}.yaml: no pipeline writes this table" for path in definitions]
    by_table, dashboard_problems = read_dashboards(root)
    problems += dashboard_problems
    problems += add_numbers(root, tables)
    apis, api_problems = read_apis(root, tables)
    problems += api_problems
    terms, rules_problems = _terms(root)
    problems += rules_problems
    for table in tables.values():
        table["dashboards"] = by_table.get(table["id"], [])
    return {
        "tables": sorted(tables.values(), key=lambda table: (LAYERS.index(table["layer"]), table["id"])),
        "apis": apis,
        "terms": terms,
        "owners": sorted({job.owner for job in jobs.found if job.owner}),
        "domains": sorted(path.name for path in (root / "airflow/dags/domains").iterdir() if path.is_dir()),
        "problems": jobs.problems + problems,
    }


def _definitions(root: Path) -> tuple[dict[str, Json], list[str]]:
    found, problems = {}, []
    for path in sorted((root / DEFINITIONS).rglob("*.yaml")):
        name = path.relative_to(root).as_posix()
        try:
            content = read_yaml(path, name)
            _check_definition(content, name)
        except ReadError as error:
            problems.append(str(error))
        else:
            found[path.relative_to(root / DEFINITIONS).with_suffix("").as_posix()] = content
    return found, problems


def _check_definition(content: Json, name: str) -> None:
    columns = content.get("columns")
    if not isinstance(columns, list) or not all(
        isinstance(column, dict) and {"name", "type", "description"} <= set(column) for column in columns
    ):
        raise ReadError(f"{name}: each column needs a name, a type and a description")
    if missing := [key for key in ("description", "owner", "keys") if not content.get(key)]:
        raise ReadError(f"{name}: {', '.join(missing)} is missing")


def _live_problems(job: Job, definition: Json | None) -> list[str]:
    """Other tools trust the mark: Trino would read a live table without it as Parquet."""
    if definition is None or bool(definition.get("live")) == job.follows_changes:
        return []
    fault = (
        "CDC writes this table: add live: true"
        if job.follows_changes
        else "live: true, but CDC does not write it"
    )
    return [f"{DEFINITIONS}/{_path(job.target)}.yaml: {fault}"]


def _path(dataset: Dataset) -> str:
    return f"{dataset.layer}/{dataset.domain}/{dataset.name}"


def source_table(source: SourceTable) -> Json:
    system = source_system(source.system, source.database)
    return {
        "id": source.id,
        "name": source.name,
        "title": title_of(source.name.rsplit(".", 1)[-1]),
        "layer": "source",
        "domain": title_of(source.database),
        "owner": "",
        "meaning": f"The table {source.name} of the {source.system} database {source.database}.",
        "system": system,
        "refresh": "Every day",
        "age": None,
        "checks": [],
        "columns": [],
        "inputs": [],
    }


def _table(job: Job, definition: Json | None) -> Json:
    target = job.target
    live = job.follows_changes
    inputs = [source.id for source in job.sources] + [item.id for item in job.inputs]
    keys = definition["keys"] if definition else job.keys
    table: Json = {
        "id": target.id,
        "name": target.name,
        "title": title_of(target.name) + (" (live)" if live else ""),
        "layer": target.layer,
        "domain": title_of(target.domain),
        "owner": definition["owner"] if definition else job.owner,
        "meaning": definition["description"] if definition else _meaning(job),
        "refresh": "Every day",
        "schedule": "All the time" if job.continuous else schedule_text(job.schedule, job.waits_for),
        "age": None,
        "checks": [
            {"text": rule_text(rule), "action": action_text(rule), **reason(rule)} for rule in job.rules
        ],
        "columns": _columns(job, definition, keys),
        "inputs": inputs,
        "path": _path(target),
        "format": "delta" if live else "parquet",
        "checksStored": not live or bool(job.rules),
        "madeBy": {
            "kind": "change_stream" if live else "orchestrator",
            "pipeline": job.pipeline,
            "engine": job.engine,
            "file": job.file,
        },
        "described": definition is not None,
    }
    if job.rules_unread:
        table["checksUnread"] = True
    if job.task:
        table["madeBy"]["task"] = job.task
    if job.query:
        table["sql"] = job.query.strip()
    return table


def _meaning(job: Job) -> str:
    names = " and ".join(source.name for source in job.sources)
    if job.follows_changes:
        return f"The rows of {names} as they are now: each change in the database arrives here by itself."
    return f"Copy of {names} from {job.sources[0].system}, before anything is done to it." if names else ""


def _columns(job: Job, definition: Json | None, keys: Any) -> list[Json]:
    if definition is None:
        return [
            {"name": name, "title": title_of(name), "type": "text", "meaning": "", "from": []}
            for name in job.columns
        ]
    return [
        {
            "name": column["name"],
            "title": title_of(column["name"]),
            "type": _shown_as(column["type"]),
            "stored": column["type"],
            "meaning": column["description"],
            "from": [],
            **({"key": True} if column["name"] in keys else {}),
            **({"personal": True} if column.get("personal") else {}),
        }
        for column in definition["columns"]
    ]


def _shown_as(kind: str) -> str:
    return "number" if kind.startswith("decimal") else SHOWN_AS.get(kind, "text")


def _terms(root: Path) -> tuple[list[Json], list[str]]:
    """The rules that the owner decided: a heading, and the first paragraph below it."""
    path = root / BUSINESS_RULES
    if not path.exists():
        return [], []
    try:
        page = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [], [f"{BUSINESS_RULES}: cannot be read ({type(error).__name__})"]
    chapters = re.split(r"^## ", page, flags=re.M)
    decided = next((chapter for chapter in chapters if chapter.startswith(DECIDED)), "")
    terms = []
    for section in re.split(r"^### ", decided, flags=re.M)[1:]:
        heading, _, text = section.partition("\n")
        paragraph = " ".join(text.strip().split("\n\n", 1)[0].split())
        terms.append(
            {"term": re.sub(r"^\d+\. ", "", heading.strip()), "meaning": re.sub(r"[`*]", "", paragraph)}
        )
    return terms, []
