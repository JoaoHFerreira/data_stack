"""Checks one pipeline file: its structure, and for each task the image, the service account and the job."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import replace
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml
from dag_factory.config import (
    DEFAULTS_FILE,
    ConfigError,
    clash_message,
    discover,
    find_clashes,
    load_pipeline,
)

from pipeline_check.credentials import CredentialScan
from pipeline_check.findings import Finding, Problem, nearest, unknown_name
from pipeline_check.jobs import JobRules
from pipeline_check.repository import Repository
from pipeline_check.templates import OnlyAirflowKnows, TemplateMistake, Templates

IN_POD = ("kubernetes_pod", "docker")
_TASK_ERROR = re.compile(r"task '(?P<task>[^']+)':? (?P<message>.*)", re.DOTALL)


class NotChecked(Exception):  # noqa: N818  # an answer, not an error
    """The job may be right or wrong: this check cannot tell. The message is the reason."""


class UnreadableJob(Exception):  # noqa: N818
    """The text after ``--job-json`` is no job."""


class PipelineCheck:
    """``mistakes`` and ``not_checked`` hold the findings after :meth:`run`."""

    def __init__(self, repository: Repository, path: Path) -> None:
        self.path = path
        self.mistakes: list[Finding] = []
        self.not_checked: list[Finding] = []
        self.repository = repository
        self.scan = CredentialScan()

    def run(self) -> PipelineCheck:
        self._check_structure()
        defaults = self._read(self.path.with_name(DEFAULTS_FILE))
        pipeline = self._read(self.path)
        tasks = pipeline.pop("tasks", None)
        self._add(None, self.scan.problems(pipeline))
        templates = Templates(self.path.parents[2], _mapping(pipeline.get("params")))
        shared = {**_mapping(defaults.get("default_args")), **_mapping(pipeline.get("default_args"))}
        for task in tasks if isinstance(tasks, list) else []:
            if isinstance(task, dict):
                TaskCheck(self, templates, task, shared).run()
        self._add(None, self.scan.problems_in_text(self.path.read_text(encoding="utf-8")))
        self.mistakes, self.not_checked = self._hide(self.mistakes), self._hide(self.not_checked)
        return self

    def _check_structure(self) -> None:
        """What the DAG factory says when Airflow loads the file."""
        try:
            load_pipeline(self.path)
        except ConfigError as exc:
            text = str(exc)
            for file in (self.path, self.path.with_name(DEFAULTS_FILE)):
                text = text.replace(f"{file}: ", "")
            match = _TASK_ERROR.fullmatch(text)
            self.add_mistake(match["task"] if match else None, Problem(match["message"] if match else text))

    def _read(self, path: Path) -> dict[str, Any]:
        """Empty when it cannot be read: the DAG factory has said why."""
        try:
            return _mapping(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (OSError, yaml.YAMLError):
            return {}

    def _add(self, task: str | None, problems: Iterator[Problem]) -> None:
        for problem in problems:
            self.add_mistake(task, problem)

    def add_mistake(self, task: str | None, problem: Problem) -> None:
        self.mistakes.append(self._finding(task, problem))

    def add_not_checked(self, task: str, reason: str) -> None:
        self.not_checked.append(self._finding(task, Problem(reason)))

    def _finding(self, task: str | None, problem: Problem) -> Finding:
        return Finding(short_name(self.path), task, problem)

    def _hide(self, findings: list[Finding]) -> list[Finding]:
        """Last: a message can quote a password that is found after it."""
        return [replace(item, problem=self.scan.hide_in(item.problem)) for item in findings]


class TaskCheck:
    def __init__(
        self, pipeline: PipelineCheck, templates: Templates, task: dict[str, Any], shared: Any
    ) -> None:
        self._pipeline = pipeline
        self._repository = pipeline.repository
        self._scan = pipeline.scan
        self._templates = templates
        self._task = task
        self._settings = {**shared, **task}
        self._id = str(task.get("task_id", "?"))

    def run(self) -> None:
        for problem in self._find_credentials():
            self._mistake(problem)
        if self._task.get("operator") not in IN_POD:
            return
        try:
            image = self._image()
            if self._task["operator"] == "kubernetes_pod":
                self._check_account(image)
            self._check_job(image)
        except NotChecked as reason:
            self._pipeline.add_not_checked(self._id, str(reason))

    def _mistake(self, problem: Problem) -> None:
        self._pipeline.add_mistake(self._id, problem)

    def _image(self) -> str:
        """The name of our image. A misspelled one counts as the nearest, so that its job is still checked."""
        reference = self._settings.get("image")
        if not isinstance(reference, str):
            self._mistake(Problem("is missing.", "image"))
            raise NotChecked("its job, because it has no image")
        registry, _, name = self._render(reference, "image").rpartition("/")
        name = re.split("[:@]", name)[0]
        if name in self._repository.images:
            return name
        if registry:
            raise NotChecked(f"its image and its job: {name} is not built in this repository")
        self._mistake(unknown_name("image", name, self._repository.images))
        near = nearest(name, self._repository.images)
        if not near:
            raise NotChecked("its job, because the image is not known")
        return near

    def _check_account(self, image: str) -> None:
        namespace = self._settings.get("namespace", self._repository.default_namespace)
        if namespace not in self._repository.pod_namespaces:
            self._mistake(unknown_name("namespace", namespace, self._repository.pod_namespaces))
            return
        accounts = [name for name, where in self._repository.service_accounts.items() if where == namespace]
        account = self._settings.get("service_account_name")
        expected = _account_of(image, accounts)
        if account is None:
            message = f"is missing. Use {expected or ' or '.join(accounts)}."
            self._mistake(Problem(message, "service_account_name"))
        elif account not in accounts:
            self._mistake(unknown_name("service_account_name", account, accounts))
        elif expected and account != expected and not self._settings.get("cmds"):
            message = f'"{account}" is not the account of {image}. Use {expected}.'
            self._mistake(Problem(message, "service_account_name", expected))

    def _check_job(self, image: str) -> None:
        if self._settings.get("cmds"):
            raise NotChecked("it runs a command of its own (cmds), not a job")
        if not JobRules.exist_for(image):
            raise NotChecked(f"the job of {image}")
        if self._job_text is None:
            key, arguments = self._arguments()
            if "--job" in arguments:
                raise NotChecked("its job, a file inside the pod (--job)")
            self._mistake(Problem("must give the job: --job-json, and then the job.", key))
            return
        try:
            job = self._read_job(self._job_text)
        except (TemplateMistake, UnreadableJob) as exc:
            self._mistake(Problem(str(exc)))
            return
        rules = JobRules(self._repository.root / "processors", image)
        for problem in rules.problems(self._scan.without_secrets(job)):
            self._mistake(problem)
        if image.startswith("rust-") and _mapping(job.get("engine_options")).get("rust"):
            raise NotChecked("engine_options.rust: only the Rust program knows these settings")

    def _arguments(self) -> tuple[str, list[Any]]:
        key = "arguments" if self._task.get("operator") == "kubernetes_pod" else "command"
        arguments = self._settings.get(key)
        return key, arguments if isinstance(arguments, list) else []

    @cached_property
    def _job_text(self) -> str | None:
        _, arguments = self._arguments()
        found = "--job-json" in arguments[:-1]
        return str(arguments[arguments.index("--job-json") + 1]) if found else None

    def _read_job(self, text: str) -> dict[str, Any]:
        try:
            job = json.loads(self._render(text, "job"))
        except json.JSONDecodeError as exc:
            raise UnreadableJob(f"the job is not valid JSON: {exc}") from None
        if not isinstance(job, dict):
            raise UnreadableJob("the job must be a mapping")
        return job

    def _find_credentials(self) -> Iterator[Problem]:
        yield from self._scan.problems(self._task)
        if self._job_text is not None:
            try:
                job = self._read_job(self._job_text)
            except (TemplateMistake, NotChecked, UnreadableJob):
                job = None  # `_check_job` says why
            yield from self._scan.in_job(job, self._job_text)

    def _render(self, text: str, what: str) -> str:
        try:
            return self._templates.render(text)
        except OnlyAirflowKnows as exc:
            raise NotChecked(f"its {what}: {exc}") from None


def _account_of(image: str, accounts: list[str]) -> str | None:
    """Named after the layer of the image, or after the image (k8s/RUNTIME_CONTRACT.md, section 2)."""
    layer = image.rpartition("-")[2]
    return next((name for name in (f"{layer}-runner", image) if name in accounts), None)


def clashes(repository: Repository, chosen: list[Path]) -> Iterator[Finding]:
    """Files that would be the same DAG: Airflow builds none of them."""
    for dag_id, files in find_clashes(discover(repository.domains)).items():
        if any(file in chosen for file in files):
            names = [Path(short_name(file)) for file in files]
            yield Finding(str(names[0]), None, Problem(clash_message(dag_id, names)))


def check_defaults(folder: Path) -> list[Finding]:
    """The settings that a domain shares: only passwords, the rest is seen in each pipeline."""
    path = folder / DEFAULTS_FILE
    if not path.exists():
        return []
    scan = CredentialScan()
    text = path.read_text(encoding="utf-8")
    try:
        problems = list(scan.problems(yaml.safe_load(text)))
    except yaml.YAMLError:
        problems = []  # every pipeline of the domain says it
    return [Finding(short_name(path), None, item) for item in (*problems, *scan.problems_in_text(text))]


def short_name(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
