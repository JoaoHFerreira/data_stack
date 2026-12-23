"""Assemble Airflow DAGs from validated pipeline definitions."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from dag_factory.config import (
    ConfigError,
    PipelineSpec,
    clash_message,
    discover,
    find_clashes,
    load_pipeline,
)
from dag_factory.operator_factory import OperatorFactory

if TYPE_CHECKING:
    from airflow import DAG

log = logging.getLogger(__name__)

DAGS_DIR = Path(__file__).parents[1]


def build_dag(spec: PipelineSpec) -> DAG:
    """Create the DAG, one operator per task, then wire the dependencies."""
    from airflow import DAG

    # A template can include a file by its path from dags/: {% include 'domains/.../query.sql' %}.
    dag_args = {"template_searchpath": str(DAGS_DIR), **spec.dag_args}
    dag = DAG(dag_id=spec.dag_id, **dag_args)
    operators = {
        task.task_id: OperatorFactory.create(task.operator, task.task_id, dag, task.arguments)
        for task in spec.tasks
    }
    for task in spec.tasks:
        for parent in task.upstream:
            operators[parent] >> operators[task.task_id]
    return dag


def build_all(domains_dir: Path, strict: bool = False) -> dict[str, DAG]:
    """Build every pipeline under ``domains_dir``.

    A broken file is logged and skipped so that it cannot take every other domain down
    with it (all DAGs come from one Airflow file). Files that share a dag_id are all
    skipped: none of them can be told to be the right one. ``strict=True`` raises instead,
    which is what the tests and CI use to reject a bad definition before it is deployed.
    """
    dags: dict[str, DAG] = {}
    for path in _without_clashes(list(discover(Path(domains_dir))), strict):
        try:
            spec = load_pipeline(path)
            dags[spec.dag_id] = build_dag(spec)
        except Exception:
            if strict:
                raise
            log.exception("Skipping pipeline %s", path)
    return dags


def _without_clashes(paths: list[Path], strict: bool) -> list[Path]:
    """``paths`` without the files that share a dag_id, each such dag_id logged or raised."""
    skipped: set[Path] = set()
    for dag_id, files in find_clashes(paths).items():
        message = clash_message(dag_id, files)
        if strict:
            raise ConfigError(message)
        log.error("Skipping pipelines: %s", message)
        skipped.update(files)
    return [path for path in paths if path not in skipped]
