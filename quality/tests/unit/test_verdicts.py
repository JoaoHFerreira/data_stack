"""From the answer of dbt to what is stored, without a lake."""

from __future__ import annotations

import datetime as dt
import json
import runpy
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from quality_checks import cli
from quality_checks.project import Answer, DbtProject
from quality_checks.results import SCHEMA, ResultStore, file_name
from quality_checks.verdicts import IncompleteProjectError, TableVerdict, read_verdicts

SILVER = Path(__file__).resolve().parents[3] / "processors/duckdb/silver/src/silver_duckdb/results.py"
PARCELS, MESSAGES = "s3://lake/silver/operations/shipments", "s3://lake/silver/operations/shipment_events"
SOURCES = {
    "source.q.operations.shipments": {"meta": {"delta_table_path": PARCELS}},
    "source.q.operations.shipment_events": {"meta": {"delta_table_path": MESSAGES}},
}


def check(name: str, table: str, column: str) -> dict:
    return {
        "unique_id": f"test.q.{name}_{table}",
        "resource_type": "test",
        "name": f"{name}_{table}",
        "column_name": column,
        "test_metadata": {"name": name},
        "depends_on": {"nodes": [f"source.q.operations.{table}"]},
        "config": {"severity": "ERROR", "meta": {}},
    }


def query(about: str | None = "operations.shipment_events") -> dict:
    return {
        "unique_id": "test.q.have_a_parcel",
        "resource_type": "test",
        "name": "have_a_parcel",
        "depends_on": {"nodes": list(SOURCES)},
        "config": {"severity": "warn", "meta": {"about": about} if about else {}},
    }


def verdicts(tests: list[dict], **statuses: tuple[str, int | None]) -> dict[str, TableVerdict]:
    manifest = {"sources": SOURCES, "nodes": {test["unique_id"]: test for test in tests}}
    found = [
        {"unique_id": f"test.q.{name}", "status": status, "failures": failures}
        for name, (status, failures) in statuses.items()
    ]
    return {one.target: one for one in read_verdicts(manifest, found)}


UNIQUE = check("unique", "shipment_events", "event_id")


def test_a_rule_is_named_as_the_silver_engines_name_it():
    (verdict,) = verdicts([UNIQUE], unique_shipment_events=("pass", 0)).values()
    assert verdict.quality == [{"rule": "unique:event_id", "action": "fail", "violations": 0}]
    assert (verdict.status, verdict.error) == ("ok", None)


def test_a_warning_belongs_to_the_table_it_names_and_is_no_failure():
    found = verdicts([query()], have_a_parcel=("warn", 2))
    assert list(found) == [MESSAGES]
    assert found[MESSAGES].status == "ok"
    assert found[MESSAGES].quality == [{"rule": "have_a_parcel", "action": "warn", "violations": 2}]


def test_an_error_fails_the_table_with_its_number():
    verdict = verdicts([UNIQUE], unique_shipment_events=("fail", 3))[MESSAGES]
    assert verdict.status == "failed"
    assert verdict.error == "quality gate failed: unique:event_id (action fail): 3 violation(s)"


@pytest.mark.parametrize("statuses", [{}, {"unique_shipment_events": ("error", None)}])
def test_a_check_without_an_answer_is_no_verdict(statuses):
    """dbt could not ask, or did not name the check at all."""
    verdict = verdicts([UNIQUE], **statuses)[MESSAGES]
    assert (verdict.status, verdict.unanswered) == ("error", ["unique:event_id"])


def test_no_check_at_all_is_not_a_good_end():
    with pytest.raises(IncompleteProjectError):
        read_verdicts({}, [])


def test_a_query_over_two_tables_has_to_say_which_one_it_is_about():
    with pytest.raises(IncompleteProjectError, match="have_a_parcel"):
        verdicts([query(about=None)])


def test_the_stored_file_is_like_the_one_of_the_silver_jobs():
    silver = runpy.run_path(str(SILVER))
    assert silver["SCHEMA"].equals(SCHEMA)
    assert silver["file_name"](MESSAGES, "night") == file_name(MESSAGES, "night")


def test_a_second_attempt_replaces_the_file_of_the_first(tmp_path):
    (tmp_path / "live").mkdir()
    store = ResultStore(str(tmp_path / "live"), "night", dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
    entry = {"rule": "unique:event_id", "action": "fail"}
    store.write(TableVerdict(MESSAGES, [{**entry, "violations": 1}]))
    store.write(TableVerdict(MESSAGES, [{**entry, "violations": 0}]))
    (row,) = pq.read_table(tmp_path / "live").to_pylist()
    assert (row["status"], row["violations"], row["engine"], row["rows_in"]) == ("ok", 0, "dbt", None)


def test_a_lake_that_nobody_named_stops_before_dbt(monkeypatch, capsys):
    monkeypatch.delenv("LAKE_QUALITY_URI", raising=False)
    monkeypatch.setenv("LAKE_SILVER_URI", "s3://lake/silver")
    with pytest.raises(SystemExit) as stopped:
        cli.main([])
    assert stopped.value.code == 2
    assert "LAKE_QUALITY_URI" in capsys.readouterr().err


@pytest.mark.parametrize("dbt_exit_code", [0, 2])
def test_a_bad_end_of_dbt_is_never_a_good_one(tmp_path, monkeypatch, dbt_exit_code):
    """Also when its files look complete."""
    (tmp_path / "live").mkdir()
    monkeypatch.setenv("LAKE_SILVER_URI", "s3://lake/silver")
    monkeypatch.setenv("LAKE_QUALITY_URI", str(tmp_path))
    manifest = {"sources": SOURCES, "nodes": {UNIQUE["unique_id"]: UNIQUE}}
    found = {"results": [{"unique_id": UNIQUE["unique_id"], "status": "pass", "failures": 0}]}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "run_results.json").write_text(json.dumps(found))
    monkeypatch.setattr(DbtProject, "run", lambda *_: Answer(dbt_exit_code, "", tmp_path))
    assert cli.main([]) == (0 if dbt_exit_code == 0 else 1)
