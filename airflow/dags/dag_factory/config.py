"""Load and validate pipeline definitions written in YAML.

Layout::

    domains/
        <domain>/              one folder per domain
            _defaults.yaml     optional: DAG settings shared by every pipeline of the domain
            <pipeline>.yaml    one file per DAG, whose dag_id is "<domain>__<pipeline>"

This module does not import Airflow, so the definitions can be validated anywhere
(tests, CI, a pre-commit hook) without an Airflow installation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from dag_factory.operator_factory import OperatorFactory
from dag_factory.tables import NAME, written_table

DEFAULTS_FILE = "_defaults.yaml"
DAG_ID_SEPARATOR = "__"

# Keys of a task entry that the factory reads itself; every other key goes to the operator.
TASK_KEYS = ("task_id", "operator", "upstream", "downstream")

# Values written as durations ("90s", "5m", "1h30m", "2d" or a number of seconds).
DURATION_KEYS = ("retry_delay", "max_retry_delay", "execution_timeout", "sla", "dagrun_timeout")
# Values written as dates or datetimes; a bare date means midnight UTC.
DATE_KEYS = ("start_date", "end_date")

# Applied when neither the domain nor the pipeline sets them, so that a new pipeline
# never starts backfilling or running daily by accident.
FACTORY_DEFAULTS: dict[str, Any] = {"schedule": None, "catchup": False}

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DURATION_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


class ConfigError(ValueError):
    """A pipeline definition is invalid. The message names the file and the problem."""


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    operator: str
    upstream: tuple[str, ...]
    arguments: dict[str, Any]

    @property
    def table(self) -> str | None:
        """The table of the lake that it writes, such as ``silver/commerce/orders``."""
        return written_table(self.arguments.get("arguments")) if self.operator == "kubernetes_pod" else None


@dataclass(frozen=True)
class PipelineSpec:
    dag_id: str
    domain: str
    source: Path
    dag_args: dict[str, Any]
    tasks: tuple[TaskSpec, ...]
    waits_for: tuple[str, ...] = ()
    """The tables of ``schedule: {tables: [...]}``: it runs when each of them was written again."""


def discover(domains_dir: Path) -> Iterator[Path]:
    """Yield every pipeline file, domain by domain, in a stable order."""
    if not domains_dir.is_dir():
        return
    for domain_dir in sorted(p for p in domains_dir.iterdir() if p.is_dir()):
        if domain_dir.name.startswith((".", "_")):
            continue
        for path in sorted(domain_dir.glob("*.y*ml")):
            if path.suffix in (".yaml", ".yml") and not path.name.startswith("_"):
                yield path


def dag_id_of(path: Path) -> str:
    """The dag_id of a pipeline file: its folder is the domain, its name the pipeline."""
    return f"{path.parent.name}{DAG_ID_SEPARATOR}{path.stem}"


def find_clashes(paths: Iterable[Path]) -> dict[str, list[Path]]:
    """The dag_ids that more than one file defines, such as orders.yaml and orders.yml of one domain."""
    files: dict[str, list[Path]] = {}
    for path in paths:
        files.setdefault(dag_id_of(path), []).append(path)
    return {dag_id: found for dag_id, found in files.items() if len(found) > 1}


def clash_message(dag_id: str, files: list[Path]) -> str:
    names = " and ".join(str(path) for path in files)
    return f"dag_id {dag_id!r} is defined by {names}: keep one of these files or rename it"


def load_pipeline(path: Path) -> PipelineSpec:
    """Read one pipeline file, merge its domain defaults and validate the result."""
    path = Path(path)
    domain = path.parent.name
    name = path.stem
    for kind, value in (("domain", domain), ("pipeline", name)):
        if not _NAME_RE.match(value):
            raise ConfigError(f"{path}: {kind} name {value!r} may only use letters, digits, '_' and '-'")

    defaults_path = path.parent / DEFAULTS_FILE
    domain_defaults = _read_mapping(defaults_path) if defaults_path.exists() else {}
    if "tasks" in domain_defaults:
        raise ConfigError(f"{defaults_path}: 'tasks' belongs in a pipeline file, not in {DEFAULTS_FILE}")

    raw = _read_mapping(path)
    raw_tasks = raw.pop("tasks", None)
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ConfigError(f"{path}: 'tasks' must be a non-empty list")

    dag_id = dag_id_of(path)
    try:
        dag_args = _merge_dag_args(domain_defaults, raw, domain, path)
        tasks = _parse_tasks(raw_tasks)
        waits_for = _tables_of_schedule(dag_args, tasks)
    except ConfigError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    return PipelineSpec(
        dag_id=dag_id, domain=domain, source=path, dag_args=dag_args, tasks=tasks, waits_for=waits_for
    )


# --------------------------------------------------------------------------- DAG level


def _merge_dag_args(
    domain_defaults: dict[str, Any], pipeline: dict[str, Any], domain: str, path: Path
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(FACTORY_DEFAULTS)
    merged.update({k: v for k, v in domain_defaults.items() if k not in ("default_args", "tags")})
    merged.update({k: v for k, v in pipeline.items() if k not in ("default_args", "tags")})

    default_args = {}
    for layer in (domain_defaults, pipeline):
        section = layer.get("default_args") or {}
        if not isinstance(section, dict):
            raise ConfigError("'default_args' must be a mapping")
        default_args.update(section)
    merged["default_args"] = _convert_values(default_args, "default_args")

    tags: list[str] = [f"domain:{domain}"]
    for layer in (domain_defaults, pipeline):
        section = layer.get("tags") or []
        if not isinstance(section, list):
            raise ConfigError("'tags' must be a list")
        tags.extend(str(tag) for tag in section if str(tag) not in tags)
    merged["tags"] = tags

    if merged.get("params") is not None and not isinstance(merged["params"], dict):
        raise ConfigError("'params' must be a mapping")
    if "start_date" not in merged and "start_date" not in merged["default_args"]:
        raise ConfigError(f"'start_date' is required (set it here or in {DEFAULTS_FILE})")
    merged.setdefault("doc_md", f"Generated from `domains/{domain}/{path.name}`.")
    return _convert_values(merged, "dag")


def _tables_of_schedule(dag_args: dict[str, Any], tasks: tuple[TaskSpec, ...]) -> tuple[str, ...]:
    """The tables that a pipeline waits for. A schedule of Airflow, such as a cron line, names none."""
    schedule = dag_args["schedule"]
    if not isinstance(schedule, dict):
        return ()
    if set(schedule) != {"tables"}:
        raise ConfigError("'schedule' must be a cron line or {tables: [...]}")
    tables = schedule["tables"]
    if not isinstance(tables, list) or not tables:
        raise ConfigError("'schedule.tables' must be a list with at least one table")
    for table in tables:
        if not isinstance(table, str) or not NAME.fullmatch(table):
            raise ConfigError(f"'schedule.tables': {table!r} is not a table such as silver/commerce/orders")
    if own := [task for task in tasks if task.table in tables]:
        raise ConfigError(
            f"task {own[0].task_id!r}: writes {own[0].table}, and 'schedule.tables' waits for it: "
            "the pipeline would start itself again and again"
        )
    return tuple(dict.fromkeys(tables))


# -------------------------------------------------------------------------- task level


def _parse_tasks(raw_tasks: list[Any]) -> tuple[TaskSpec, ...]:
    entries: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_tasks):
        entries[_validated_task_id(index, raw, entries)] = raw

    # Normalise "downstream" into "upstream" so there is a single kind of edge.
    upstream: dict[str, list[str]] = {task_id: [] for task_id in entries}
    for task_id, raw in entries.items():
        for edge_from, edge_to in _declared_edges(task_id, raw, entries):
            if edge_from not in upstream[edge_to]:
                upstream[edge_to].append(edge_from)
    _check_acyclic(upstream)

    return tuple(
        TaskSpec(
            task_id=task_id,
            operator=raw["operator"],
            upstream=tuple(upstream[task_id]),
            arguments=_convert_values(
                {k: v for k, v in raw.items() if k not in TASK_KEYS}, f"task {task_id!r}"
            ),
        )
        for task_id, raw in entries.items()
    )


def _validated_task_id(index: int, raw: Any, entries: dict[str, dict[str, Any]]) -> str:
    if not isinstance(raw, dict):
        raise ConfigError(f"tasks[{index}] must be a mapping")
    task_id = raw.get("task_id")
    if not task_id or not isinstance(task_id, str):
        raise ConfigError(f"tasks[{index}] needs a 'task_id'")
    if task_id in entries:
        raise ConfigError(f"task_id {task_id!r} is declared twice")
    operator = raw.get("operator")
    if operator not in OperatorFactory.available():
        raise ConfigError(
            f"task {task_id!r}: unknown operator {operator!r}; "
            f"available: {', '.join(OperatorFactory.available())}"
        )
    return task_id


def _declared_edges(
    task_id: str, raw: dict[str, Any], entries: dict[str, dict[str, Any]]
) -> Iterator[tuple[str, str]]:
    """Yield (parent, child) for every 'upstream' and 'downstream' entry of one task."""
    for key in ("upstream", "downstream"):
        for other in _as_list(raw.get(key), f"task {task_id!r}: '{key}'"):
            if other not in entries:
                raise ConfigError(f"task {task_id!r}: '{key}' names unknown task {other!r}")
            if other == task_id:
                raise ConfigError(f"task {task_id!r} depends on itself")
            yield (other, task_id) if key == "upstream" else (task_id, other)


def _check_acyclic(upstream: dict[str, list[str]]) -> None:
    remaining = {task_id: set(parents) for task_id, parents in upstream.items()}
    while remaining:
        ready = [task_id for task_id, parents in remaining.items() if not parents]
        if not ready:
            raise ConfigError(f"dependency cycle between tasks: {', '.join(sorted(remaining))}")
        for task_id in ready:
            del remaining[task_id]
        for parents in remaining.values():
            parents.difference_update(ready)


# ------------------------------------------------------------------------------ values


def parse_duration(value: Any, where: str = "duration") -> timedelta:
    """Turn 90, "90s", "5m", "1h30m" or "2d" into a timedelta."""
    if isinstance(value, timedelta):
        return value
    if isinstance(value, bool):
        raise ConfigError(f"{where}: {value!r} is not a duration")
    if isinstance(value, (int, float)):
        return timedelta(seconds=value)
    text = str(value).strip().replace(" ", "")
    if text.isdigit():
        return timedelta(seconds=int(text))
    match = _DURATION_RE.match(text)
    if not text or not match:
        raise ConfigError(f"{where}: {value!r} is not a duration (use e.g. 90, '30s', '5m', '1h30m', '2d')")
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)


def parse_date(value: Any, where: str = "date") -> datetime:
    """Turn a YAML date or datetime into a timezone-aware datetime (UTC unless stated)."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ConfigError(f"{where}: {value!r} is not an ISO date such as 2025-01-01") from None
    else:
        raise ConfigError(f"{where}: {value!r} is not a date")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _convert_values(values: dict[str, Any], where: str) -> dict[str, Any]:
    converted = dict(values)
    for key in DURATION_KEYS:
        if converted.get(key) is not None:
            converted[key] = parse_duration(converted[key], f"{where}: '{key}'")
    for key in DATE_KEYS:
        if converted.get(key) is not None:
            converted[key] = parse_date(converted[key], f"{where}: '{key}'")
    return converted


def _as_list(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise ConfigError(f"{where} must be a task_id or a list of task_ids")


def _read_mapping(path: Path) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as handle:
            content = yaml.safe_load(handle)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from None
    if content is None:
        return {}
    if not isinstance(content, dict):
        raise ConfigError(f"{path}: the file must contain a mapping at the top level")
    return content
