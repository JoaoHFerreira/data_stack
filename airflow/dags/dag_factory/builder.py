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
from dag_factory.tables import DAGS_DIR, dataset_uri

if TYPE_CHECKING:
    from airflow import DAG

log = logging.getLogger(__name__)


def build_dag(spec: PipelineSpec) -> DAG:
    """Create the DAG, one operator per task, then wire the dependencies."""
    from airflow.datasets import Dataset

    from airflow import DAG

    # A template can include a file by its path from dags/: {% include 'domains/.../query.sql' %}.
    dag_args = {"template_searchpath": str(DAGS_DIR), **spec.dag_args}
    if spec.waits_for:
        dag_args["schedule"] = [Dataset(dataset_uri(table)) for table in spec.waits_for]
    dag = DAG(dag_id=spec.dag_id, **dag_args)
    operators = {
        task.task_id: OperatorFactory.create(task.operator, task.task_id, dag, task.arguments)
        for task in spec.tasks
    }
    for task in spec.tasks:
        # Always, also when nobody waits for the table: the one who wants to does not edit this pipeline.
        # Airflow tells the ones that wait only when the task succeeds.
        if task.table:
            operators[task.task_id].add_outlets([Dataset(dataset_uri(task.table))])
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
