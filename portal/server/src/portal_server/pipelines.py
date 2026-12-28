"""Reads the jobs of the batch pipelines, and what CDC writes, from the files that run them.

Nothing here runs a pipeline or talks to Airflow. A file that cannot be read is a `ReadError` with its
name, so that one bad pipeline does not hide the others.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jinja2
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

from portal_server.connectors import Secret

DAGS = Path("airflow/dags")
APPLIER = Path("k8s/charts/cdc-applier/values.yaml")
CONNECTORS = Path("cdc/connectors/instances")
DATASET = re.compile(r"s3://[^/]+/(?P<layer>bronze|silver|gold)/(?P<domain>.+)/(?P<name>[^/]+)")
IMAGE = re.compile(r"(?:.*/)?(?P<engine>[a-z]+)-(?P<layer>bronze|silver|gold):.*")
DIALECTS = {"postgres": "postgres", "mysql": "mysql"}
SYSTEMS = {"postgres": "PostgreSQL", "mysql": "MySQL"}
TOPIC_PARTS = 5
# What Airflow fills in for each run. Any value will do: none of them is part of the name of a table.
RUN = {
    "run_id": "run",
    "ds": "2026-01-01",
    "ds_nodash": "20260101",
    "ts": "2026-01-01T00:00:00+00:00",
    "ts_nodash": "20260101T000000",
}


class ReadError(Exception):
    """A file of the repository cannot be understood. The message names it."""


@dataclass(frozen=True)
class Dataset:
    layer: str
    domain: str
    name: str

    @property
    def id(self) -> str:
        return "-".join((self.layer, self.domain, self.name)).replace("_", "-").replace("/", "-")


@dataclass(frozen=True)
class SourceTable:
    system: str
    database: str
    name: str
    """As the database calls it: `sales.orders` in PostgreSQL, `shipments` in MySQL."""

    @property
    def id(self) -> str:
        return f"source-{self.database}-{self.name}".replace("_", "-").replace(".", "-")


@dataclass(frozen=True)
class Job:
    """One table that somebody writes, and how."""

    target: Dataset
    pipeline: str
    owner: str
    schedule: str | None
    """A cron line; None when nothing starts it, or when it waits for tables."""
    file: str
    engine: str
    sources: tuple[SourceTable, ...] = ()
    inputs: tuple[Dataset, ...] = ()
    columns: tuple[str, ...] = ()
    """Only the ones the job names itself."""
    rules: tuple[dict[str, Any], ...] = ()
    keys: tuple[str, ...] = ()
    query: str | None = None
    continuous: bool = False
    task: str = ""
    """The task of the pipeline that writes the table. Empty for CDC: no pipeline makes it."""
    waits_for: tuple[str, ...] = ()
    """The tables that start the pipeline when each of them was written again: `silver/shop/orders`."""
    follows_changes: bool = False
    """It gets each change of a database (CDC): Delta files, no runs. Its checks: live_checks.py."""
    rules_unread: bool = False
    """A file with checks could not be read, so `rules` is empty and says nothing about the table."""


@dataclass(frozen=True)
class WayIn:
    """How the jobs that exist reach a database."""

    source: dict[str, Any]
    """The `source` of a bronze job, without a table or a query."""
    secret: Secret


@dataclass
class Jobs:
    found: list[Job] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def read_jobs(root: Path) -> Jobs:
    jobs = Jobs()
    for path in _pipeline_files(root):
        try:
            jobs.found += _pipeline_jobs(root, path)
        except ReadError as error:
            jobs.problems.append(str(error))
    try:
        jobs.found += _cdc_jobs(root)
    except ReadError as error:
        jobs.problems.append(str(error))
    return jobs


def way_in(root: Path, system: str) -> WayIn | None:
    """`system` as `source_system` writes it. None: no pipeline reads this database yet, and nobody else knows
    its address in the cluster."""
    for path in _pipeline_files(root):
        try:
            tasks = read_yaml(path, path.name).get("tasks", [])
            found = next(filter(None, (_way_in(_templates(root), task, system) for task in tasks)), None)
        except (ReadError, jinja2.TemplateError, ValueError, KeyError, TypeError):
            continue  # `read_jobs` says what is wrong with this file
        if found:
            return found
    return None


def source_system(kind: str, database: str) -> str:
    return f"{kind}, database {database}"


def _way_in(templates: jinja2.Environment, task: dict[str, Any], system: str) -> WayIn | None:
    text = _job_text(task)
    source = json.loads(_render(templates, text)).get("source", {}) if text else {}
    if "database" not in source or source_system(SYSTEMS[source["type"]], source["database"]) != system:
        return None
    for secret in task.get("secrets", []):
        if secret["env"] == source.get("password_env"):
            names = ("type", "host", "port", "database", "user", "password_env")
            return WayIn(
                {name: source[name] for name in names if name in source},
                Secret(name=secret["secret"], key=secret["key"], variable=secret["env"]),
            )
    return None


# ------------------------------------------------------------------ batch
class _Variables:
    """Airflow's `var.value`: here every variable has the default that the pipeline gives it."""

    def get(self, name: str, default: str | None = None) -> str:
        if default is None:
            raise jinja2.UndefinedError(f"the variable {name} has no default")
        return default


def _pipeline_files(root: Path) -> list[Path]:
    return sorted((root / DAGS / "domains").glob("*/[!_]*.yaml"))


def _templates(root: Path) -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.FileSystemLoader(root / DAGS), undefined=jinja2.StrictUndefined, autoescape=False
    )


def _pipeline_jobs(root: Path, path: Path) -> list[Job]:
    file = path.relative_to(root).as_posix()
    pipeline = read_yaml(path, file)
    defaults_path = path.with_name("_defaults.yaml")
    defaults = read_yaml(defaults_path, file) if defaults_path.exists() else {}
    owner = {**defaults.get("default_args", {}), **pipeline.get("default_args", {})}.get("owner", "")
    schedule, waits_for = _schedule(pipeline.get("schedule", defaults.get("schedule")), file)
    templates = _templates(root)
    found = []
    for task in pipeline.get("tasks", []):
        try:
            text = _job_text(task)
            image = IMAGE.fullmatch(_render(templates, str(task.get("image", ""))))
            if text is None or image is None:
                continue
            job = json.loads(_render(templates, text))
            found.append(
                Job(
                    target=dataset(job["target"]["path"]),
                    pipeline=f"{path.parent.name}__{path.stem}",
                    owner=owner,
                    schedule=schedule,
                    waits_for=waits_for,
                    file=file,
                    engine=image["engine"],
                    **_reads(image["layer"], job),
                    rules=_rules(image["layer"], job),
                    task=str(task.get("task_id", "")),
                )
            )
        except (jinja2.TemplateError, SqlglotError, ValueError, KeyError, TypeError) as error:
            reason = f"{type(error).__name__}: {error}"
            raise ReadError(f"{file}, task {task.get('task_id', '?')}: {reason}") from error
    return found


def _schedule(schedule: Any, file: str) -> tuple[str | None, tuple[str, ...]]:
    """A cron line, or the tables of `{tables: [...]}` (airflow/README.md, "Waiting for tables")."""
    if not isinstance(schedule, dict):
        return schedule, ()
    tables = schedule.get("tables")
    if not isinstance(tables, list) or not all(isinstance(table, str) for table in tables):
        raise ReadError(f"{file}: schedule must be a cron line or {{tables: [...]}}")
    return None, tuple(tables)


def _rules(layer: str, job: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """With the two that a gold job makes itself from `keys` (processors/GOLD_JOB_SPEC.md, "Job")."""
    rules = tuple(job.get("quality", {}).get("rules", []))
    if layer != "gold":
        return rules
    return (*({"type": kind, "columns": job["keys"]} for kind in ("not_null", "unique")), *rules)


def _job_text(task: dict[str, Any]) -> str | None:
    arguments = task.get("arguments") or []
    return arguments[arguments.index("--job-json") + 1] if "--job-json" in arguments else None


def _render(templates: jinja2.Environment, text: str) -> str:
    return templates.from_string(text).render(var={"value": _Variables()}, **RUN)


def _reads(layer: str, job: dict[str, Any]) -> dict[str, Any]:
    if layer == "bronze":
        return _reads_database(job["source"])
    if layer == "silver":
        keys = job.get("deduplicate", {}).get("keys", [])
        return {"inputs": (dataset(job["source"]["path"]),), "keys": tuple(keys)}
    return {
        "inputs": tuple(dataset(item["path"]) for item in job["inputs"].values()),
        "keys": tuple(job.get("keys", [])),
        "query": job["query"],
    }


def _reads_database(source: dict[str, Any]) -> dict[str, Any]:
    kind, database = source["type"], source["database"]
    if "table" in source:
        names, columns = [source["table"]], []
    else:
        query = sqlglot.parse_one(source["query"], dialect=DIALECTS[kind])
        ctes = {cte.alias for cte in query.find_all(exp.CTE)}
        tables = (".".join(part.name for part in table.parts) for table in query.find_all(exp.Table))
        names = sorted({name for name in tables if name not in ctes})
        columns = [name for name in getattr(query, "named_selects", []) if name != "*"]
    return {
        "sources": tuple(SourceTable(SYSTEMS[kind], database, name) for name in names),
        "columns": tuple(columns),
    }


def dataset(path: str) -> Dataset:
    parts = DATASET.fullmatch(path.rstrip("/"))
    if not parts:
        raise ValueError(f"{path} is not a table of the lake")
    return Dataset(**parts.groupdict())


# ------------------------------------------------------------------ CDC
def _cdc_jobs(root: Path) -> list[Job]:
    path = root / APPLIER
    if not path.exists():
        return []
    databases = dict(_connectors(root))
    file = APPLIER.as_posix()
    found = []
    try:
        for name, settings in read_yaml(path, file)["jobs"].items():
            continuous = settings.get("continuous", True)
            for table in settings["spec"]["tables"]:
                found.append(
                    Job(
                        target=dataset(table["target"]["path"]),
                        pipeline=f"cdc-applier {name}",
                        owner="",
                        schedule=None if continuous else settings["once"]["schedule"],
                        continuous=continuous,
                        file=file,
                        engine="cdc",
                        follows_changes=True,
                        sources=(_captured(table["topic"], databases),),
                    )
                )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ReadError(f"{file}: {type(error).__name__}: {error}") from error
    return found


def _connectors(root: Path) -> Iterator[tuple[tuple[str, str], tuple[str, str | None]]]:
    """(domain, source) of the topic -> kind of database, and its name when the topic does not say it."""
    for path in sorted((root / CONNECTORS).glob("*/*.env")):
        lines = (line.split("=", 1) for line in path.read_text().splitlines() if re.match(r"[A-Z_]+=", line))
        settings = {key: value.strip() for key, value in lines}
        yield (settings["DOMAIN"], settings["SOURCE_NAME"]), (settings["TEMPLATE"], settings.get("DB_NAME"))


def _captured(topic: str, databases: dict[tuple[str, str], tuple[str, str | None]]) -> SourceTable:
    """`cdc.<domain>.<source>.<schema>.<table>`: in MySQL the schema is the database."""
    parts = topic.split(".")
    if len(parts) != TOPIC_PARTS:
        raise ValueError(f"topic {topic} is not cdc.<domain>.<source>.<schema>.<table>")
    _, domain, source, schema, table = parts
    kind, database = databases[domain, source]
    if database is None:
        return SourceTable(SYSTEMS[kind], schema, table)
    return SourceTable(SYSTEMS[kind], database, f"{schema}.{table}")


def read_yaml(path: Path, name: str) -> dict[str, Any]:
    try:
        content = yaml.safe_load(path.read_text())
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as error:
        raise ReadError(f"{name}: {error}") from error
    if not isinstance(content, dict):
        raise ReadError(f"{name}: expected keys and values")
    return content
