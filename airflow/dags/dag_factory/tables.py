"""Which table of the lake a task writes, read from its job without Airflow.

A pipeline can wait for tables (`schedule: {tables: [silver/commerce/orders]}`), and the task that writes one
does not have to say so: its job already names the place. The name of a table is
`<layer>/<domain>/<table>`. It is the same in every environment, whatever `lake_silver_uri` holds.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jinja2
from jinja2.sandbox import SandboxedEnvironment

DAGS_DIR = Path(__file__).parents[1]
NAME = re.compile(r"(?:bronze|silver|gold)/\w+/\w+")
_PLACE = re.compile(rf"s3://[^/]+/(?P<name>{NAME.pattern})/?")
_LAYER_VARIABLE = re.compile(r"lake_(\w+)_uri")


class _Variables:
    """Airflow's ``var.value``, where each folder of the lake is the one that its Variable is named after."""

    def get(self, name: str, default: Any = None) -> Any:
        layer = _LAYER_VARIABLE.fullmatch(name)
        return f"s3://lake/{layer[1]}" if layer else (default if default is not None else name)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return self.get(name)


# ChainableUndefined: `{{ run_id }}` and `{{ dag_run.conf.x }}` are empty: no name of a table needs them.
_TEMPLATES = SandboxedEnvironment(
    loader=jinja2.FileSystemLoader(DAGS_DIR), undefined=jinja2.ChainableUndefined, autoescape=False
)


def written_table(arguments: Any) -> str | None:
    """The table that the job in these arguments writes. None: there is no job, or nobody can tell."""
    if not isinstance(arguments, list) or "--job-json" not in arguments[:-1]:
        return None
    text = str(arguments[arguments.index("--job-json") + 1])
    try:
        path = json.loads(_TEMPLATES.from_string(text).render(var={"value": _Variables()}))["target"]["path"]
        place = _PLACE.fullmatch(path)
    # A wrong job is not a reason to lose the DAG: check-pipelines says what is wrong, and the pod does.
    except (jinja2.TemplateError, ValueError, KeyError, TypeError):
        return None
    return place["name"] if place else None


def dataset_uri(table: str) -> str:
    """The name of a table for Airflow. It is no address: Airflow only compares it."""
    return f"lake://{table}"
