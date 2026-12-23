"""Pipelines as the files that our Airflow reads: airflow/README.md, "Writing a pipeline". It asks no server.

A name, a query or a meaning can hold any text of a person. In the job it becomes JSON, where a brace of a
template is written as `\\u007b`: Airflow fills in what this module puts there, and nothing else.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from portal_server.connectors import PLACES, FileChange, PipelineSpec, PipelineStep

DOMAINS = "airflow/dags/domains"
NAME = re.compile(r"[a-z][a-z0-9_]*")
IMAGE = re.compile(r"[a-z]+-(?P<layer>bronze|silver|gold)")
IMAGE_TAG = "{{ var.value.get('data_stack_image_tag', 'dev') }}"
# The Variables of k8s/RUNTIME_CONTRACT.md, section 7.
TEMPLATES = {
    **{
        f"${{lake.{layer}}}": f"{{{{ var.value.get('lake_{layer}_uri', 's3://lake/{layer}') }}}}"
        for layer in ("bronze", "silver", "gold", "quarantine", "quality")
    },
    "${lake.runs}": "s3://{{ var.value.get('lake_bucket', 'lake') }}/_runs",
    "${run.id}": "{{ run_id }}",
    "${run.time}": "{{ ts_nodash }}",
}
PLACE = re.compile(r"\$\{[a-z]+\.[a-z]+\}")
# The second letter is enough to make plain text of it.
NO_TEMPLATE = {"{{": r"{\u007b", "{%": r"{\u0025", "{#": r"{\u0023"}
RESOURCES = {
    "requests": {"cpu": "250m", "memory": "512Mi"},
    "limits": {"cpu": "1", "memory": "1Gi"},
}
WIDTH = 100


class AirflowFiles:
    def write(self, pipeline: PipelineSpec) -> list[FileChange]:
        for name in (pipeline.domain, pipeline.name):
            if not NAME.fullmatch(name):
                raise ValueError(f"{name!r} cannot be the name of a pipeline or a domain")
        layers = [_layer(step) for step in pipeline.steps]
        content = {
            "description": _one_line(pipeline.description),
            "schedule": {"tables": [*pipeline.after_tables]} if pipeline.after_tables else pipeline.schedule,
            "tags": ["portal", *dict.fromkeys(layers)],
            "default_args": {"owner": pipeline.owner},
            "tasks": [_task(pipeline, step) for step in pipeline.steps],
        }
        text = yaml.dump(content, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10_000)
        about = "# Made by the data portal from a request, which `description` says. Change it as any file."
        path = f"{DOMAINS}/{pipeline.domain}/{pipeline.name}.yaml"
        return [FileChange(path=path, content=f"{about}\n{text}")]


def _layer(step: PipelineStep) -> str:
    found = IMAGE.fullmatch(step.image)
    if not found:
        raise ValueError(f"{step.image} is not an image of a layer")
    return found["layer"]


def _task(pipeline: PipelineSpec, step: PipelineStep) -> dict[str, Any]:
    layer = _layer(step)
    password = step.secret
    return {
        "task_id": step.name,
        "operator": "kubernetes_pod",
        **({"upstream": [*step.after]} if step.after else {}),
        "image": f"{step.image}:{IMAGE_TAG}",
        "service_account_name": f"{layer}-runner",
        "labels": {
            "data-stack.io/layer": layer,
            "data-stack.io/domain": pipeline.domain,
            "data-stack.io/pipeline": pipeline.name,
        },
        # The second one only exists where the lake is MinIO.
        "env_from": [{"config_map": "lake-config"}, {"secret": "lake-s3-credentials", "optional": True}],
        **(
            {"secrets": [{"secret": password.name, "key": password.key, "env": password.variable}]}
            if password
            else {}
        ),
        "resources": RESOURCES,
        "arguments": ["--job-json", _job_text(step.job)],
    }


def _job_text(job: Mapping[str, Any]) -> str:
    text = _readable(job)
    for start, plain in NO_TEMPLATE.items():
        text = text.replace(start, plain)
    return PLACE.sub(_template, text)


def _template(place: re.Match[str]) -> str:
    if place[0] not in PLACES:
        raise ValueError(f"{place[0]} is not a place that a job can name")
    return TEMPLATES[place[0]]


def _readable(value: Any, indent: int = 0) -> str:
    """JSON with a line for each part that does not fit in one."""
    line = json.dumps(value)
    if indent + len(line) <= WIDTH or not value or not isinstance(value, Mapping | Sequence | str):
        return line
    if isinstance(value, str):
        return line
    inner = indent + 1
    if isinstance(value, Mapping):
        parts = [f"{json.dumps(key)}: {_readable(item, inner)}" for key, item in value.items()]
        start, end = "{", "}"
    else:
        parts = [_readable(item, inner) for item in value]
        start, end = "[", "]"
    return start + f",\n{' ' * inner}".join(parts) + end


def _one_line(text: str) -> str:
    return " ".join(text.split())


class _Dumper(yaml.SafeDumper):
    """Text of several lines as a block, lists below their key, and nothing shared between two tasks."""

    def ignore_aliases(self, data: Any) -> bool:
        return True

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        return super().increase_indent(flow, False)


def _text(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", text, style="|" if "\n" in text else None)


_Dumper.add_representer(str, _text)
