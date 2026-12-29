"""What `quality-checks` finds in tables that cdc-applier wrote, what it stores, and how it ends.

It uses a key with the rights of `silver-runner` that it needs: read silver, write quality.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.dataset as ds
import pytest
from deltalake import DeltaTable, write_deltalake
from pyarrow.fs import FileType, S3FileSystem

from conftest import ADMIN, PROJECT, READER, RUNNER, Lake

PERSON = "Maria Exemplo"
NEW, SETTLED = 1, 60  # minutes; a message counts after 15
ORPHANS = "messages_have_a_parcel"
CUSTOMER = {  # no connector sends these columns; a table that was not built again still has them
    "first_name": PERSON,
    "last_name": PERSON,
    "email": f"{PERSON}@example.com",
    "phone": f"+55 {PERSON}",
    "tax_id": f"id {PERSON}",
}
SALES = {
    "customers": "customer_id",
    "orders": "order_id",
    "order_items": "order_item_id",
    "payments": "payment_id",
}
KEYS = {
    **{f"sales/{table}": key for table, key in SALES.items()},
    "operations/inventory": "inventory_id",
    "operations/stock_movements": "movement_id",
    "operations/shipments": "shipment_id",
    "operations/shipment_events": "event_id",
}
CHECKS = 2 * len(KEYS) + 1
IMAGE = os.environ.get("QUALITY_IMAGE", "quality-checks:dev")


@dataclass(frozen=True)
class Outcome:
    exit_code: int
    text: str
    lines: dict[str, dict]


class Tables:
    """Three parcels with two messages each, and three rows in each other table, in a lake of its own."""

    def __init__(self, lake: Lake, bucket: str) -> None:
        self.lake, self.address = lake, lake.address
        lake.add(bucket)
        self.silver, self.quality = f"s3://{bucket}/silver", f"s3://{bucket}/quality"
        self.parcels = f"{self.silver}/operations/shipments"
        self.messages = f"{self.silver}/operations/shipment_events"
        self.admin = lake.keys(ADMIN) | {"AWS_S3_ALLOW_UNSAFE_RENAME": "true"}

    def fill(self) -> Tables:
        self.change(self.parcels, "shipment_id", [self.parcel(number) for number in (1, 2, 3)])
        self.receive([(1, 1), (2, 1), (3, 2), (4, 2), (5, 3), (6, 3)])
        others = [name for name in KEYS if name not in ("operations/shipments", "operations/shipment_events")]
        self.lake.write(*(self.rows(name, (1, 2, 3)) for name in others))
        return self

    def rows(self, name: str, numbers: tuple[int, ...], op: str = "c") -> dict:
        """A change of a table that has no part in a query over several tables."""
        more = CUSTOMER if name == "sales/customers" else {}
        kind = {"connector": "postgres"} if name.startswith("sales/") else {}
        if name == "sales/customers":
            kind["delete_mode"] = "soft"  # as in the chart cdc-applier
        rows = [{KEYS[name]: number, **more} for number in numbers]
        path = f"{self.silver}/{name}"
        return {"path": path, "key": KEYS[name], "rows": rows, "op": op, "minutes_ago": SETTLED, **kind}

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

    def delete_with_cascade(self, number: int) -> None:
        """MySQL reports the parcel, and not the messages that ON DELETE CASCADE deletes with it."""
        self.change(self.parcels, "shipment_id", [self.parcel(number)], op="d")

    def write_beside_the_applier(self, event: int | None) -> None:
        """The applier merges on the key, so only a fault or somebody else can write such a row."""
        kind = pa.decimal128(20, 0)
        row = {"event_id": pa.array([event], kind), "shipment_id": pa.array([1], kind)}
        write_deltalake(
            self.messages, pa.table(row), mode="append", schema_mode="merge", storage_options=self.admin
        )

    def write_customer_beside_the_applier(self, number: int | None) -> None:
        row = {"customer_id": pa.array([number], pa.int64())}
        row |= {name: pa.array([value]) for name, value in CUSTOMER.items()}
        path = f"{self.silver}/sales/customers"
        write_deltalake(path, pa.table(row), mode="append", schema_mode="merge", storage_options=self.admin)

    def environment(self, user: tuple[str, str] = RUNNER) -> dict[str, str]:
        return {"LAKE_SILVER_URI": self.silver, "LAKE_QUALITY_URI": self.quality, **self.lake.keys(user)}

    def check(self, run_id: str = "night", user: tuple[str, str] = RUNNER) -> Outcome:
        program = Path(sys.executable).with_name("quality-checks")
        command = [program, "--project", PROJECT, "--run-id", run_id]
        inherited = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
        return outcome(command, inherited | self.environment(user))

    def stored(self) -> list[dict]:
        """The one query that reads all results: the folder is one table."""
        lake = S3FileSystem(
            access_key=ADMIN[0], secret_key=ADMIN[1], endpoint_override=f"http://{self.address}"
        )
        folder = f"{self.quality.removeprefix('s3://')}/live"
        if lake.get_file_info(folder).type == FileType.NotFound:
            return []
        return ds.dataset(folder, filesystem=lake, format="parquet").to_table().to_pylist()

    def found(self) -> dict[str, tuple[str, int]]:
        return {row["rule"]: (row["status"], row["violations"]) for row in self.stored()}


def outcome(command: list, environment: dict[str, str]) -> Outcome:
    result = subprocess.run(command, env=environment, capture_output=True, text=True, check=False)
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    return Outcome(
        result.returncode, result.stdout + result.stderr, {one.get("target", ""): one for one in lines}
    )


@pytest.fixture
def empty(lake, request) -> Tables:
    return Tables(lake, request.node.name.replace("_", "-")[:60].strip("-"))


@pytest.fixture
def tables(empty) -> Tables:
    return empty.fill()


def test_good_tables_end_well_and_every_check_is_stored(tables):
    answer = tables.check()
    assert answer.exit_code == 0, answer.text
    rows = tables.stored()
    asked = {(row["target"], row["rule"], row["action"]) for row in rows}
    on_keys = set()
    for name, key in KEYS.items():
        place = f"{tables.silver}/{name}"
        on_keys |= {(place, f"not_null:{key}", "fail"), (place, f"unique:{key}", "fail")}
    assert asked == {*on_keys, (tables.messages, ORPHANS, "warn")}
    assert len(rows) == CHECKS
    assert {(row["run_id"], row["engine"], row["status"], row["violations"]) for row in rows} == {
        ("night", "dbt", "ok", 0)
    }


def test_messages_of_a_deleted_parcel_are_a_warning_with_their_number(tables):
    tables.delete_with_cascade(2)
    answer = tables.check()
    assert answer.exit_code == 0, answer.text
    assert "WARN 2" in answer.text
    assert tables.found()[ORPHANS] == ("ok", 2)


def test_a_new_message_does_not_count_yet(tables):
    """The two tables are written at different moments, so the parcel may still be on its way."""
    tables.receive([(7, 99)], minutes_ago=NEW)
    assert tables.check().exit_code == 0
    assert tables.found()[ORPHANS] == ("ok", 0)


def test_a_key_that_is_there_twice_or_missing_is_stored_and_then_an_error(tables):
    tables.write_beside_the_applier(event=1)
    tables.write_beside_the_applier(event=None)
    answer = tables.check()
    assert answer.exit_code == 1
    assert tables.found()["unique:event_id"] == ("failed", 2), "both rows, as in the silver jobs"
    assert tables.found()["not_null:event_id"] == ("failed", 1)
    assert tables.found()["unique:shipment_id"] == ("ok", 0)


def test_a_customer_that_is_there_twice_or_has_no_key_is_an_error(tables):
    """A table of PostgreSQL. A deleted customer stays, marked, so its key still counts."""
    tables.lake.write(tables.rows("sales/customers", (3,), op="d"))
    kept = DeltaTable(f"{tables.silver}/sales/customers", storage_options=tables.admin).to_pyarrow_dataset()
    assert sorted(kept.to_table()["_deleted"].to_pylist()) == [False, False, True]
    assert tables.check().exit_code == 0
    tables.write_customer_beside_the_applier(3)
    tables.write_customer_beside_the_applier(None)
    answer = tables.check()
    assert answer.exit_code == 1
    assert tables.found()["unique:customer_id"] == ("failed", 2)
    assert tables.found()["not_null:customer_id"] == ("failed", 1)
    assert {row["target"] for row in tables.stored() if row["status"] == "failed"} == {
        f"{tables.silver}/sales/customers"
    }


def test_a_missing_table_is_an_error_and_no_verdict(empty):
    empty.change(empty.parcels, "shipment_id", [empty.parcel(1)])
    answer = empty.check()
    assert answer.exit_code == 1
    assert answer.lines[empty.messages]["status"] == "error"
    assert {row["target"] for row in empty.stored()} == {empty.parcels}


def test_a_lake_that_does_not_answer_is_an_error(tables):
    tables.lake = Lake("127.0.0.1:1")
    answer = tables.check()
    assert answer.exit_code == 1
    assert {line["status"] for line in answer.lines.values()} == {"error"}


def test_a_result_that_cannot_be_stored_is_an_error(tables):
    answer = tables.check(user=READER)
    assert answer.exit_code == 1
    assert "could not be stored" in answer.lines[tables.parcels]["error"]
    assert tables.stored() == []


def test_a_second_attempt_leaves_one_file_and_another_night_adds_one(tables):
    tables.check()
    tables.delete_with_cascade(2)
    tables.check()
    assert tables.found()[ORPHANS] == ("ok", 2)
    assert len(tables.stored()) == CHECKS
    tables.check(run_id="next night")
    assert len(tables.stored()) == 2 * CHECKS


def test_files_that_were_replaced_are_not_read(tables):
    """Compaction writes the rows again in one file; the old files stay in the folder for days."""
    tables.receive([(7, 3)])
    DeltaTable(tables.messages, storage_options=tables.admin).optimize.compact()
    assert tables.check().exit_code == 0
    assert set(tables.found().values()) == {("ok", 0)}


def test_no_personal_value_is_printed_or_kept(tables, tmp_path):
    tables.delete_with_cascade(2)
    tables.write_beside_the_applier(event=1)
    tables.write_customer_beside_the_applier(1)
    command = [
        Path(sys.executable).with_name("dbt"),
        "test",
        "--project-dir",
        PROJECT,
        "--profiles-dir",
        PROJECT,
    ]
    command += ["--target-path", tmp_path, "--log-path", tmp_path]
    outcome(command, {"PATH": os.environ["PATH"], "HOME": str(tmp_path), **tables.environment()})
    written = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert {"dbt.log", "run_results.json"} <= {path.name for path in written}
    assert not [path for path in written if PERSON.encode() in path.read_bytes()]
    assert PERSON not in tables.check().text + str(tables.stored())


@pytest.mark.docker
def test_the_image_checks_the_lake_with_a_read_only_disk(tables):
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode:
        missing = pytest.fail if os.environ.get("REQUIRE_IMAGE") else pytest.skip
        missing(f"image {IMAGE} not found: run `make image` first")
    tables.delete_with_cascade(2)
    variables = [part for pair in tables.environment().items() for part in ("--env", "=".join(pair))]
    options = ["--rm", "--network", "host", "--read-only", "--tmpfs", "/tmp", "--memory", "2g", *variables]
    answer = outcome(["docker", "run", *options, IMAGE, "--run-id", "night"], dict(os.environ))
    assert answer.exit_code == 0, answer.text
    assert tables.found()[ORPHANS] == ("ok", 2)
