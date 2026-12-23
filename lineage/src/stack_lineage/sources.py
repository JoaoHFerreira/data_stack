"""Where jobs come from: a job file, a pipeline of the DAG factory, a run record, the CDC applier."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jinja2
import yaml
from jinja2.sandbox import SandboxedEnvironment

from stack_lineage.connectors import Connector, TopicTables
from stack_lineage.errors import LineageError
from stack_lineage.specs import Job, parse_cdc_job, parse_job
from stack_lineage.suggest import did_you_mean, near


@dataclass(frozen=True)
class JobRun:
    """A job, and what its run reported when that is known. ``problem`` replaces an unreadable job."""

    label: str
    job: Job | None = None
    result: Mapping[str, Any] | None = None
    problem: str | None = None
    engine: str | None = (
        None  # duckdb, spark, rust or cdc-applier, when the pipeline or the result line tells
    )

    @property
    def wrote(self) -> bool:
        """A run that failed left its table as it was, whatever its job says."""
        return self.result is None or self.result.get("status") == "ok"

    @property
    def finished_at(self) -> str:
        return str((self.result or {}).get("finished_at") or "")


def read_job_file(path: Path) -> JobRun:
    return _parsed(str(path), read_yaml(path), None)


def read_records(path: Path) -> list[JobRun]:
    """Run records (``{"job": ..., "result": ...}``): one file, or every ``.json`` below a folder."""
    files = sorted(path.rglob("*.json")) if path.is_dir() else [path]
    if not files:
        raise LineageError(f"no run record below {path}")
    return [_read_record(file) for file in files]


def _read_record(path: Path) -> JobRun:
    record = read_yaml(path)
    if not isinstance(record, dict) or not isinstance(record.get("result"), dict):
        raise LineageError(f"{path} is not a run record: it needs `job` and `result`")
    result = record["result"]
    return _parsed(str(path), record.get("job"), result, result.get("engine"))


def read_cdc_jobs(path: Path, connectors: Iterable[Connector] = ()) -> list[JobRun]:
    """One entry per table of the applier: its job file, or the values of the cdc-applier chart.

    ``connectors`` (:func:`stack_lineage.connectors.read_connectors`) say which table is behind a topic.
    """
    content = read_yaml(path)
    if not isinstance(content, dict) or not (isinstance(content.get("jobs"), dict) or "tables" in content):
        raise LineageError(f"{path} is neither a job of the CDC applier nor the values of its chart")
    jobs: dict[str, Any] = {"": content}
    if "tables" not in content:
        jobs = {f".{name}": (job or {}).get("spec") for name, job in content["jobs"].items()}
    find_source = TopicTables(connectors)
    return [run for name, raw in jobs.items() for run in _cdc_tables(f"{path}{name}", raw, find_source)]


def _cdc_tables(label: str, raw: Any, find_source: TopicTables) -> list[JobRun]:
    try:
        tables = parse_cdc_job(raw, find_source)
    except LineageError as reason:
        return [JobRun(label, problem=str(reason))]
    return [JobRun(f"{label}: {table.topic}", table, engine="cdc-applier") for table in tables]


def _parsed(label: str, raw: Any, result: Mapping[str, Any] | None, engine: str | None = None) -> JobRun:
    try:
        return JobRun(label, parse_job(raw), result, engine=engine)
    except LineageError as reason:
        return JobRun(label, problem=str(reason), result=result)


def read_yaml(path: Path) -> Any:
    if not path.exists():
        raise _no_such_file(path)
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise LineageError(f"cannot read {path}: {exc}") from None


def _no_such_file(path: Path) -> LineageError:
    beside = [file.name for file in path.parent.iterdir()] if path.parent.is_dir() else []
    found = tuple(str(path.parent / name) for name in near(path.name, beside))
    hint = f".{did_you_mean(found)}" if found else ""
    return LineageError(f"cannot read {path}: there is no such file{hint}", found)


class _VariableStub:
    """Stands for Airflow's ``var.value``: the given variables, else the default in the template."""

    def __init__(self, variables: Mapping[str, str]):
        self._variables = variables

    def get(self, name: str, default: str | None = None) -> str:
        value = self._variables.get(name, default)
        if value is None:
            raise LineageError(f"the Airflow variable {name} has no default: give it with --var {name}=...")
        return value

    def __getattr__(self, name: str) -> str:
        return self.get(name)


class _OnlyAirflowKnows(jinja2.StrictUndefined):
    """A value of the DAG run, such as ``ts_nodash``: its template stays in the text."""

    def __str__(self) -> str:  # type: ignore[override]  # the parent only raises
        return f"{{{{ {self._undefined_name} }}}}"


def _templates(folder: Path) -> SandboxedEnvironment:
    """Without the filters and tests that would replace a value of the DAG run by a guess.

    ``folder`` is where Airflow finds the files of ``{% include %}``.
    """
    environment = SandboxedEnvironment(undefined=_OnlyAirflowKnows, loader=jinja2.FileSystemLoader(folder))
    for name in ("default", "d"):
        del environment.filters[name]
    for name in ("defined", "undefined"):
        del environment.tests[name]
    return environment


class PipelineReader:
    """Reads the jobs of a pipeline file: tasks that pass ``--job-json`` to a processor image."""

    _PROCESSOR = re.compile(r"(^|/)(?P<engine>[a-z]+)-(bronze|silver|gold)(:|@|$)")

    def __init__(self, variables: Mapping[str, str] | None = None):
        self._variables = _VariableStub(variables or {})

    def read(self, path: Path) -> list[JobRun]:
        content = read_yaml(path)
        tasks = content.get("tasks") if isinstance(content, dict) else None
        if not isinstance(tasks, list):
            raise LineageError(f"{path} is not a pipeline: it has no `tasks`")
        dag_id = f"{path.resolve().parent.name}__{path.stem}"
        templates = _templates(_dags_folder(path))
        return [self._read_task(dag_id, task, templates) for task in tasks if self._runs_a_job(task)]

    def _runs_a_job(self, task: Any) -> bool:
        """A task with a command of its own only borrows the image of a processor."""
        return self._processor(task) is not None and not task.get("cmds")

    def _processor(self, task: Any) -> re.Match[str] | None:
        """The tag is a template: only the part before it names the processor."""
        image = task.get("image") if isinstance(task, dict) else None
        return self._PROCESSOR.search(image.split("{{", 1)[0]) if isinstance(image, str) else None

    def _read_task(self, dag_id: str, task: Mapping[str, Any], templates: SandboxedEnvironment) -> JobRun:
        label = f"{dag_id}.{task.get('task_id')}"
        try:
            raw = json.loads(self._rendered(_job_argument(task.get("arguments") or []), templates))
            _refuse_templates(raw)
        except LineageError as reason:
            return JobRun(label, problem=str(reason))
        except json.JSONDecodeError as exc:
            return JobRun(label, problem=f"--job-json is not valid JSON: {exc}")
        processor = self._processor(task)
        return _parsed(label, raw, None, processor and processor["engine"])

    def _rendered(self, text: str, templates: SandboxedEnvironment) -> str:
        try:
            return templates.from_string(text).render(var={"value": self._variables})
        except jinja2.TemplateNotFound as exc:
            raise LineageError(f"the job includes {exc.name}, which is not in the dags folder") from None
        except jinja2.TemplateError as exc:
            raise LineageError(f"the job has a template that only Airflow can fill: {exc}") from None


def _dags_folder(path: Path) -> Path:
    """Pipelines are in ``dags/domains/<domain>/``, and an include is written from ``dags/``."""
    folders = path.resolve().parents
    return next((folder.parent for folder in folders if folder.name == "domains"), folders[0])


def _refuse_templates(raw: Any) -> None:
    """Allowed only where a run reports about itself: that changes neither values nor rows."""
    used = copy.deepcopy(raw)
    if isinstance(used, dict):
        used.pop("run_log", None)
        quality = used.get("quality")
        if isinstance(quality, dict):
            quality.pop("results", None)
    left = re.search(r"\{\{.*?\}\}", json.dumps(used))
    if left:
        raise LineageError(f"the job has a template that only Airflow can fill: {left.group()}")


def _job_argument(arguments: Sequence[Any]) -> str:
    if "--job-json" not in arguments[:-1]:
        raise LineageError("the job is a file inside the pod (--job), not part of the pipeline")
    return str(arguments[arguments.index("--job-json") + 1])
