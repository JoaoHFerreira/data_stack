"""OpenLineage events. Nothing here sends them: any tool that reads OpenLineage can take the JSON.

A run gives a ``RunEvent``, the only type every tool accepts; a job that was not run gives a
``JobEvent``. What is unknown is absent from the column lineage facet and listed, with the reason,
in our own facet ``dataStack_lineageGaps``: a reader that ignores it sees less, never something
wrong.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from stack_lineage import __version__
from stack_lineage.errors import LineageError
from stack_lineage.lake import LakeFile
from stack_lineage.model import Column, Dataset, Gap, InputField, JobLineage, OutputLineage

NAMESPACE = "data-stack"
_REPOSITORY = "https://github.com/JoaoHFerreira/data_stack"
PRODUCER = f"{_REPOSITORY}/tree/main/lineage#{__version__}"
_SPEC = "https://openlineage.io/spec"
_EVENTS = f"{_SPEC}/2-0-2/OpenLineage.json#/$defs"
_GAPS_SCHEMA = (
    "https://raw.githubusercontent.com/JoaoHFerreira/data_stack/main/lineage/schemas/"
    "DataStackLineageGapsDatasetFacet.json#/$defs/DataStackLineageGapsDatasetFacet"
)

Json = dict[str, Any]


def job_event(lineage: JobLineage, at: dt.datetime) -> Json:
    """The design of a job, not tied to a run."""
    return {
        "eventTime": at.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"),
        "producer": PRODUCER,
        "schemaURL": f"{_EVENTS}/JobEvent",
        "job": _job(lineage),
        "inputs": [_input(lineage, dataset) for dataset in lineage.inputs],
        "outputs": [_output(output) for output in lineage.outputs],
    }


def run_event(lineage: JobLineage, result: Mapping[str, Any]) -> Json:
    """One finished run. A failed run wrote nothing, so its event names no output."""
    succeeded = result.get("status") == "ok"
    outputs = [_output(output) for output in lineage.outputs if _was_written(output, lineage, result)]
    return {
        "eventType": "COMPLETE" if succeeded else "FAIL",
        "eventTime": _finished_at(result),
        "producer": PRODUCER,
        "schemaURL": f"{_EVENTS}/RunEvent",
        "run": {"runId": run_id(result)},
        "job": _job(lineage),
        "inputs": [_input(lineage, dataset) for dataset in lineage.inputs],
        "outputs": outputs if succeeded else [],
    }


def run_id(result: Mapping[str, Any]) -> str:
    """``run_id``, or the same UUID taken from the file names of an image that does not print it."""
    if result.get("run_id"):
        return str(result["run_id"])
    runs = {LakeFile(str(path)).run_id for path in result.get("files") or []}
    if len(runs) != 1 or None in runs:
        raise LineageError("the result line has no run_id, and its files do not name one run")
    return str(runs.pop())


def _finished_at(result: Mapping[str, Any]) -> str:
    finished = result.get("finished_at")
    if not finished:
        raise LineageError("the result line has no finished_at")
    return str(finished)


def _was_written(output: OutputLineage, lineage: JobLineage, result: Mapping[str, Any]) -> bool:
    if output is lineage.outputs[0]:
        return True
    return bool((result.get("quarantine") or {}).get("files"))


def _facet(schema_url: str, **content: Any) -> Json:
    return {"_producer": PRODUCER, "_schemaURL": schema_url, **content}


def _official(name: str, version: str, **content: Any) -> Json:
    return _facet(f"{_SPEC}/facets/{version}/{name}.json#/$defs/{name}", **content)


def _job(lineage: JobLineage) -> Json:
    kind = "STREAMING" if lineage.is_stream else "BATCH"
    facets = {
        "jobType": _official(
            "JobTypeJobFacet", "2-0-4", processingType=kind, integration="DATA_STACK", jobType="JOB"
        )
    }
    if lineage.query is not None:
        facets["sql"] = _official("SQLJobFacet", "1-1-0", query=lineage.query, dialect=lineage.query_dialect)
    return {"namespace": NAMESPACE, "name": lineage.name, "facets": facets}


def _input(lineage: JobLineage, dataset: Dataset) -> Json:
    """The schema is stated only when it is whole: a partial one would read as "no other column"."""
    facets = _schema_facet(lineage.input_schema) if len(lineage.inputs) == 1 else {}
    return {"namespace": dataset.namespace, "name": dataset.name, "facets": facets}


def _output(output: OutputLineage) -> Json:
    fields = {name: {"inputFields": _grouped(inputs)} for name, inputs in output.columns.items()}
    facets = _schema_facet(output.schema)
    lineage = {"fields": fields}
    if output.row_inputs:
        lineage["dataset"] = _grouped(output.row_inputs)  # type: ignore[assignment]
    if output.columns or output.row_inputs:
        facets["columnLineage"] = _official("ColumnLineageDatasetFacet", "1-2-0", **lineage)
    if output.gaps:
        facets["dataStack_lineageGaps"] = _facet(_GAPS_SCHEMA, gaps=[_gap(gap) for gap in output.gaps])
    return {"namespace": output.dataset.namespace, "name": output.dataset.name, "facets": facets}


def _schema_facet(columns: tuple[Column, ...] | None) -> Json:
    if columns is None:
        return {}
    fields = [{"name": c.name} | ({"type": c.type} if c.type else {}) for c in columns]
    return {"schema": _official("SchemaDatasetFacet", "1-2-0", fields=fields)}


def _grouped(inputs: tuple[InputField, ...]) -> list[Json]:
    """One entry per input column, with every way in which it takes part."""
    entries: dict[tuple[Dataset, str], list[Json]] = {}
    for found in inputs:
        how: Json = {"type": found.how.type, "masking": found.how.masking}
        if found.how.subtype:
            how["subtype"] = found.how.subtype
        if found.how.description:
            how["description"] = found.how.description
        entries.setdefault((found.dataset, found.column), []).append(how)
    return [
        {"namespace": dataset.namespace, "name": dataset.name, "field": column, "transformations": ways}
        for (dataset, column), ways in entries.items()
    ]


def _gap(gap: Gap) -> Json:
    return {"scope": gap.scope, "reason": gap.reason} | ({"field": gap.column} if gap.column else {})
