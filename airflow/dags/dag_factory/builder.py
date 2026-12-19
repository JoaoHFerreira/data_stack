"""Assemble Airflow DAGs from validated pipeline definitions."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Dict

from dag_factory.config import PipelineSpec, discover, load_pipeline
from dag_factory.operator_factory import OperatorFactory

if TYPE_CHECKING:
    from airflow import DAG

log = logging.getLogger(__name__)


def build_dag(spec: PipelineSpec) -> "DAG":
    """Create the DAG, one operator per task, then wire the dependencies."""
    from airflow import DAG

    dag = DAG(dag_id=spec.dag_id, **spec.dag_args)
    operators = {
        task.task_id: OperatorFactory.create(task.operator, task.task_id, dag, task.arguments)
        for task in spec.tasks
    }
    for task in spec.tasks:
        for parent in task.upstream:
            operators[parent] >> operators[task.task_id]
    return dag


def build_all(domains_dir: Path, strict: bool = False) -> Dict[str, "DAG"]:
    """Build every pipeline under ``domains_dir``.

    A broken file is logged and skipped so that it cannot take every other domain down
    with it (all DAGs come from one Airflow file). ``strict=True`` raises instead, which
    is what the tests and CI use to reject a bad definition before it is deployed.
    """
    dags: Dict[str, "DAG"] = {}
    for path in discover(Path(domains_dir)):
        try:
            spec = load_pipeline(path)
            dags[spec.dag_id] = build_dag(spec)
        except Exception as exc:
            if strict:
                raise
            log.error("Skipping pipeline %s: %s", path, exc)
    return dags
