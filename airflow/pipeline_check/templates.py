"""Fills the templates of a job, with sample values for what only a run knows."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import jinja2
import jinja2.meta
from jinja2.sandbox import SandboxedEnvironment

# Any value will do: no rule of a job depends on the day it runs.
RUN = {
    "run_id": "scheduled__2026-01-01T00:00:00+00:00",
    "ds": "2026-01-01",
    "ds_nodash": "20260101",
    "ts": "2026-01-01T00:00:00+00:00",
    "ts_nodash": "20260101T000000",
}


class TemplateMistake(Exception):  # noqa: N818  # a finding, not a failure of this program
    """Airflow could not fill this template either."""


class OnlyAirflowKnows(Exception):  # noqa: N818
    """The template may be good, but its value is not known outside Airflow."""


class Variables:
    """Airflow's ``var.value``: the default that the pipeline gives, else a sample."""

    def get(self, name: str, default: Any = None) -> Any:
        if default is not None:
            return default
        return f"s3://lake/{name}" if name.endswith("_uri") else name.replace("_", "-")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return self.get(name)


class Templates:
    def __init__(self, dags: Path, params: Mapping[str, Any]) -> None:
        self._context = {**RUN, "var": {"value": Variables()}, "params": dict(params)}
        # Sandboxed: CI also runs this on the pull request of somebody else.
        self._environment = SandboxedEnvironment(
            loader=jinja2.FileSystemLoader(dags), undefined=jinja2.StrictUndefined, autoescape=False
        )

    def render(self, text: str) -> str:
        try:
            unknown = jinja2.meta.find_undeclared_variables(self._environment.parse(text)) - {*self._context}
            if unknown:
                raise OnlyAirflowKnows(
                    f"its template uses {', '.join(sorted(unknown))}, which only Airflow knows"
                )
            return self._environment.from_string(text).render(self._context)
        except jinja2.TemplateNotFound as exc:
            raise TemplateMistake(f"the job includes {exc.name}, which is not in airflow/dags") from None
        except jinja2.TemplateAssertionError as exc:
            raise OnlyAirflowKnows(f"its template cannot be filled here: {exc}") from None
        except jinja2.TemplateError as exc:
            raise TemplateMistake(f"the template is wrong: {exc}") from None
