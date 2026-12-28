"""What the checks find in tables that cdc-applier wrote. They read with the key that may only read."""

from __future__ import annotations

import pyarrow as pa
import pytest
from deltalake import DeltaTable, write_deltalake

from conftest import ADMIN, READER, Lake
from project import Answer, run

PERSON = "Maria Exemplo"
NEW, SETTLED = 1, 60  # minutes; a message counts after 15
ORPHANS = "messages_have_a_parcel"
KEYS = {
    f"source_{check}_operations_{table}_{key}"
    for check in ("not_null", "unique")
    for table, key in (("shipments", "shipment_id"), ("shipment_events", "event_id"))
}


class Tables:
    """Three parcels with two messages each, in a folder of its own."""

    def __init__(self, lake: Lake, folder: str) -> None:
        self.lake, self.silver = lake, f"s3://lake/silver/{folder}"
        self.parcels = f"{self.silver}/operations/shipments"
        self.messages = f"{self.silver}/operations/shipment_events"
        self.change(self.parcels, "shipment_id", [self.parcel(number) for number in (1, 2, 3)])
        self.receive([(1, 1), (2, 1), (3, 2), (4, 2), (5, 3), (6, 3)])

    @staticmethod
    def parcel(number: int) -> dict:
        return {"shipment_id": number, "recipient_name": PERSON}

    def change(
        self, path: str, key: str, rows: list[dict], op: str = "c", minutes_ago: int = SETTLED
    ) -> None:
        self.lake.write({"path": path, "key": key, "rows": rows, "op": op, "minutes_ago": minutes_ago})

    def receive(self, messages: list[tuple[int, int]], minutes_ago: int = SETTLED) -> None:
        text = f"left with {PERSON}"
        rows = [{"event_id": event, "shipment_id": parcel, "description": text} for event, parcel in messages]
        self.change(self.messages, "event_id", rows, minutes_ago=minutes_ago)

    def write_beside_the_applier(self, event: int | None) -> None:
        """The applier merges on the key, so only a fault or somebody else can write such a row."""
        options = self.lake.keys(ADMIN) | {"AWS_S3_ALLOW_UNSAFE_RENAME": "true"}
        kind = pa.decimal128(20, 0)
        row = {"event_id": pa.array([event], kind), "shipment_id": pa.array([1], kind)}
        write_deltalake(
            self.messages, pa.table(row), mode="append", schema_mode="merge", storage_options=options
        )

    def check(self, folder) -> Answer:
        return run("test", folder, {"LAKE_SILVER_URI": self.silver, **self.lake.keys(READER)})


@pytest.fixture
def tables(lake, request) -> Tables:
    return Tables(lake, request.node.name)


def test_good_tables_pass_every_check(tables, tmp_path):
    answer = tables.check(tmp_path)
    assert answer.exit_code == 0, answer.text
    assert answer.found() == {name: ("pass", 0) for name in KEYS | {ORPHANS}}


def test_messages_of_a_deleted_parcel_give_a_warning_with_their_number(tables, tmp_path):
    """MySQL reports a parcel that it deletes, and not the messages that ON DELETE CASCADE deletes with it."""
    tables.change(tables.parcels, "shipment_id", [tables.parcel(2)], op="d")
    answer = tables.check(tmp_path)
    assert answer.exit_code == 0, answer.text
    assert answer.found()[ORPHANS] == ("warn", 2)
    assert "WARN 2" in answer.text


def test_a_new_message_does_not_count_yet(tables, tmp_path):
    """The two tables are written at different moments, so the parcel may still be on its way."""
    tables.receive([(7, 99)], minutes_ago=NEW)
    assert tables.check(tmp_path).found()[ORPHANS] == ("pass", 0)


def test_a_key_that_is_there_twice_or_missing_is_an_error(tables, tmp_path):
    tables.write_beside_the_applier(event=1)
    tables.write_beside_the_applier(event=None)
    answer = tables.check(tmp_path)
    assert answer.exit_code == 1
    assert answer.found()["source_unique_operations_shipment_events_event_id"] == ("fail", 1)
    assert answer.found()["source_not_null_operations_shipment_events_event_id"] == ("fail", 1)


def test_a_table_that_is_not_there_is_an_error(lake, tmp_path):
    keys = lake.keys(READER)
    answer = run("test", tmp_path, {"LAKE_SILVER_URI": "s3://lake/silver/nothing", **keys})
    assert answer.exit_code == 1
    assert {status for status, _ in answer.found().values()} == {"error"}


def test_files_that_were_replaced_are_not_read(tables, tmp_path):
    """Compaction writes the rows again in one file; the old files stay in the folder for days."""
    options = tables.lake.keys(ADMIN) | {"AWS_S3_ALLOW_UNSAFE_RENAME": "true"}
    tables.receive([(7, 3)])
    DeltaTable(tables.messages, storage_options=options).optimize.compact()
    assert set(tables.check(tmp_path).found().values()) == {("pass", 0)}


def test_nothing_that_dbt_writes_holds_a_personal_value(tables, tmp_path):
    tables.change(tables.parcels, "shipment_id", [tables.parcel(2)], op="d")
    tables.check(tmp_path)
    written = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert {"dbt.log", "run_results.json"} <= {path.name for path in written}
    assert not [path for path in written if PERSON.encode() in path.read_bytes()]
