"""The catalog of this repository itself: what people really see."""

from __future__ import annotations

from pathlib import Path

import pytest

from portal_server.catalog import read_catalog
from portal_server.connections.quality import _named
from portal_server.live_checks import read_live_checks
from portal_server.pipelines import read_jobs

ROOT = Path(__file__).resolve().parents[3]
# A name that usually means a person. A column with one of these needs a decision, not a guess.
SOUNDS_PERSONAL = ("customer", "address", "email", "phone", "postal", "recipient", "birth", "ship_to_city")


@pytest.fixture(scope="module")
def catalog():
    return read_catalog(ROOT)


def test_every_file_can_be_read(catalog):
    assert catalog["problems"] == []
    assert catalog["terms"]


def test_the_checks_on_live_tables_have_the_names_that_quality_stores(catalog):
    """quality/tests/integration/test_live_tables.py finds the same five in the files of a real run."""
    stored = {
        place: {name for rule in rules for name, _ in _named(rule)}
        for place, rules in read_live_checks(ROOT).items()
    }
    assert stored == {
        "operations/shipments": {"not_null:shipment_id", "unique:shipment_id"},
        "operations/shipment_events": {"not_null:event_id", "unique:event_id", "messages_have_a_parcel"},
    }
    live = [table for table in catalog["tables"] if table.get("format") == "delta"]
    checked = {table["path"].removeprefix("silver/") for table in live if table["checks"]}
    assert checked == set(stored) and len(live) > len(checked)


def test_every_table_that_people_use_is_described(catalog):
    used = [table for table in catalog["tables"] if table["layer"] in ("silver", "gold")]
    assert {table["madeBy"]["kind"] for table in used} == {"orchestrator", "change_stream"}
    assert [table["path"] for table in used if not table["described"]] == []


def test_columns_that_sound_personal_are_marked(catalog):
    """Not in a table that somebody asked for in the portal: there a person answered for each column, and
    the text of the proposal lists the doubtful ones."""
    unmarked = [
        f"{table['path']}.{column['name']}"
        for table in catalog["tables"]
        for column in table["columns"]
        if table.get("described") and any(word in column["name"] for word in SOUNDS_PERSONAL)
        if not column.get("personal")
        if table["madeBy"]["kind"] == "change_stream" or table["madeBy"]["pipeline"] == "commerce__lake_daily"
    ]
    assert unmarked == []


def test_the_keys_of_a_definition_are_those_of_the_job(catalog):
    keys = {
        t["path"]: {c["name"] for c in t["columns"] if c.get("key")}
        for t in catalog["tables"]
        if t.get("described")
    }
    for job in read_jobs(ROOT).found:
        path = f"{job.target.layer}/{job.target.domain}/{job.target.name}"
        if path in keys and job.keys:
            assert keys[path] == set(job.keys), path
