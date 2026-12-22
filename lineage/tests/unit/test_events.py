"""Events against the schemas published by OpenLineage (``tests/openlineage``) and our own."""

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry, Resource

from stack_lineage.catalog import LineageCatalog
from stack_lineage.errors import LineageError
from stack_lineage.model import Column
from stack_lineage.openlineage import job_event, run_event, run_id
from stack_lineage.sources import JobRun
from stack_lineage.specs import parse_job

TESTS = Path(__file__).parents[1]
SCHEMAS = [
    json.loads(path.read_text())
    for path in [*(TESTS / "openlineage").glob("*.json"), *(TESTS.parent / "schemas").glob("*.json")]
]
REGISTRY: Registry[Any] = Registry().with_resources(
    (schema["$id"], Resource.from_contents(schema)) for schema in SCHEMAS
)
RUN = "fd8a2456-081b-4a07-bba8-c1e0c9e126e8"


def validate(event: dict[str, Any]) -> None:
    """The event, and each facet against the schema that its ``_schemaURL`` names."""

    def check(instance: Any, url: str) -> None:
        checker = Draft202012Validator.FORMAT_CHECKER
        Draft202012Validator({"$ref": url}, registry=REGISTRY, format_checker=checker).validate(instance)

    check(event, "https://openlineage.io/spec/2-0-2/OpenLineage.json")
    check(event, event["schemaURL"])
    for holder in (event["job"], *event["inputs"], *event["outputs"]):
        for facet in holder.get("facets", {}).values():
            check(facet, facet["_schemaURL"])


BRONZE = {
    "version": 1,
    "source": {
        "type": "postgres",
        "host": "h",
        "database": "d",
        "user": "u",
        "query": "SELECT * FROM t WHERE y",
    },
    "target": {"path": "s3://lake/bronze/o"},
}
SILVER = {
    "version": 1,
    "source": {"path": "s3://lake/bronze/o"},
    "transform": {"trim": True},
    "deduplicate": {"keys": ["x"]},
    "quality": {
        "rules": [{"type": "not_null", "columns": ["x"], "action": "quarantine"}],
        "quarantine": {"path": "s3://lake/quarantine/o"},
    },
    "audit": {"record_hash": True},
    "target": {"path": "s3://lake/silver/o"},
}
COLUMNS = (Column("x", "string"), Column("_ingested_at", "timestamp"), Column("_source", "string"))
RESULT = {"status": "ok", "run_id": RUN, "finished_at": "2026-12-22T00:52:09Z", "quarantine": {"files": []}}


def lineage_of(*jobs: dict[str, Any], columns: Any = None) -> Any:
    runs = [JobRun("t", parse_job(job)) for job in jobs]
    return LineageCatalog(runs, (lambda *_: columns) if columns else None).resolved[-1].lineage


@pytest.mark.parametrize("jobs", [(BRONZE,), (SILVER,), (BRONZE, SILVER)])
@pytest.mark.parametrize("columns", [None, COLUMNS])
def test_events_match_the_official_schemas(jobs: tuple[dict[str, Any], ...], columns: Any) -> None:
    lineage = lineage_of(*jobs, columns=columns)
    validate(job_event(lineage, dt.datetime.now(dt.UTC)))
    validate(run_event(lineage, RESULT))


def test_the_validation_itself_finds_errors() -> None:
    event = run_event(lineage_of(SILVER, columns=COLUMNS), RESULT)
    lineage = event["outputs"][0]["facets"]["columnLineage"]
    for broken in ({**lineage, "fields": {"x": {}}}, {**lineage, "dataset": [{"field": "x"}]}):
        wrong = copy.deepcopy(event)
        wrong["outputs"][0]["facets"]["columnLineage"] = broken
        with pytest.raises(ValidationError):
            validate(wrong)
    with pytest.raises(ValidationError):
        validate({**event, "run": {"runId": "not a uuid"}})


def test_unknown_columns_are_listed_and_never_given() -> None:
    (output, _) = run_event(lineage_of(SILVER), RESULT | {"quarantine": {"files": ["f"]}})["outputs"]
    assert "_record_hash" not in output["facets"]["columnLineage"]["fields"]
    assert {gap.get("field") for gap in output["facets"]["dataStack_lineageGaps"]["gaps"]} >= {
        None,
        "_record_hash",
    }
    assert "schema" not in output["facets"]


def test_a_complete_job_has_no_gaps_facet() -> None:
    event = run_event(lineage_of(BRONZE, SILVER, columns=COLUMNS), RESULT)
    (output,) = event["outputs"]
    facets = output["facets"]
    assert "dataStack_lineageGaps" not in facets
    assert facets["columnLineage"]["fields"]["x"]["inputFields"] == [
        {
            "namespace": "s3://lake",
            "name": "bronze/o",
            "field": "x",
            "transformations": [
                {"type": "DIRECT", "masking": False, "subtype": "TRANSFORMATION", "description": "trim"}
            ],
        }
    ]
    assert [entry["field"] for entry in facets["columnLineage"]["dataset"]] == ["x", "_ingested_at"]


def test_a_failed_run_wrote_nothing() -> None:
    event = run_event(lineage_of(SILVER), {**RESULT, "status": "failed"})
    assert (event["eventType"], event["outputs"]) == ("FAIL", [])
    validate(event)


def test_the_run_is_taken_from_the_files_of_an_older_image() -> None:
    assert run_id({"files": [f"a=1/part-00000-{RUN}.parquet", f"part-00001-{RUN}.parquet"]}) == RUN
    for result in ({"files": []}, {"files": ["part-0.parquet"]}):
        with pytest.raises(LineageError, match="run_id"):
            run_id(result)
