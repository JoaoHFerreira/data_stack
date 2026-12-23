"""What lineage takes from the record of a run: the lake is a folder here."""

from __future__ import annotations

import json
import time

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from conftest import answered
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections, run_records
from portal_server.connections.known import connections
from portal_server.connections.run_records import same_job
from portal_server.connectors.object_store import Store
from test_lineage import DEFINITIONS, PIPELINE, columns, complete_jobs, copy_without_names  # noqa: F401

RUN = "11111111-2222-4333-8444-555555555555"
LATER = "99999999-2222-4333-8444-555555555555"
ORDERS = "silver-shop-orders"
JOB = {
    "version": 1,
    "source": {"path": "s3://the-real-lake/bronze/shop/orders"},
    "deduplicate": {"keys": ["order_id"]},
    "quality": {
        "rules": [{"type": "not_null", "columns": ["order_id"], "action": "quarantine"}],
        "results": {"path": "s3://the-real-lake/quality/silver", "run_id": "scheduled__2026-12-22"},
    },
    "audit": {"record_hash": True},
    "run_log": {"path": "s3://the-real-lake/_runs/silver/shop/orders/20261222T021700"},
    "target": {"path": "s3://the-real-lake/silver/shop/orders"},
}
RESULT = {
    "status": "ok",
    "run_id": RUN,
    "finished_at": "2026-12-23T02:19:05Z",
    "columns": [
        {"name": "order_id", "type": "bigint", "source": "order_id"},
        {"name": "town", "type": "string", "source": "town"},
        {"name": "note", "type": "string", "source": "note"},
        {"name": "_ingested_at", "type": "timestamp", "source": "_ingested_at"},
        {"name": "_record_hash", "type": "string", "source": None},
    ],
}
FILES_SAY = "it is made from every column, and not all of them are known"


@pytest.fixture
def lake(repository, tmp_path):
    """A clean table with a hash of every column. Its job names none, and its last run was RUN."""
    copy_without_names(repository)
    path = repository / PIPELINE
    log = '"run_log": {"path": "s3://lake/_runs/silver/shop/orders/{{ ts_nodash }}"}'
    target = '"target": {"path": "s3://lake/silver/shop/orders"}'
    path.write_text(path.read_text().replace(target, f'"audit": {{"record_hash": true}}, {log}, {target}'))
    folder = tmp_path / "lake"
    write_table(folder, RUN)
    write_record(folder, JOB, RESULT)
    return folder


def write_table(folder, run, number=0):
    path = folder / f"silver/shop/orders/part-{number:05d}-{run}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    names = ("order_id", "town", "note", "_record_hash")
    pq.write_table(pa.table({name: ["a"] for name in names}), path)


def write_record(folder, job, result, dag_run="20261222T021700"):
    text = job if isinstance(job, str) else json.dumps({"job": job, "result": result})
    path = folder / f"_runs/silver/shop/orders/{dag_run}/{(result or RESULT)['run_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def catalog(repository, folder):
    found = connections({"PORTAL_LAKE_URI": str(folder)}, repository)
    content = add_connections(read_catalog(repository), found)
    assert "lineage" in answered(content)
    return content


def record_hash(repository, folder):
    return columns(catalog(repository, folder), ORDERS)["_record_hash"]


def test_the_record_knows_the_columns_that_the_files_do_not_name(repository, lake):
    content = catalog(repository, lake)
    found = columns(content, ORDERS)["_record_hash"]
    assert found["from"] == [f"bronze-shop-orders.{name}" for name in ("order_id", "town", "note")]
    assert found["how"] == "turned into a code that hides it (sha256)"
    assert found["fromRun"] == "2026-12-23T02:19:05+00:00"
    assert "unknown" not in found
    # The files still answer for what they know, without the time of a run.
    assert "fromRun" not in columns(content, ORDERS)["town"]
    assert "the-real-lake" not in json.dumps(content)


def test_without_the_lake_no_record_is_read(repository, lake):
    content = add_connections(read_catalog(repository), connections({}, repository))
    hidden = [column for column in content["tables"] if column["id"] == ORDERS]
    assert "fromRun" not in json.dumps(hidden)


def test_a_record_of_an_older_job_is_not_an_answer(repository, lake):
    path = repository / PIPELINE
    path.write_text(path.read_text().replace('"audit"', '"transform": {"exclude": ["note"]}, "audit"'))
    found = record_hash(repository, lake)
    assert found["from"] == [] and "fromRun" not in found
    assert found["unknown"] == f"{FILES_SAY}; the job was changed after its last run, 23 Dec 2026, 02:19 UTC"


def test_the_record_is_the_one_of_the_run_that_wrote_the_table(repository, lake):
    """A later run failed: the table is still the one of the run before."""
    failed = {**RESULT, "status": "failed", "run_id": LATER, "columns": RESULT["columns"][:1]}
    write_record(lake, JOB, failed, "20261223T021700")
    assert record_hash(repository, lake)["fromRun"].startswith("2026-12-23T02:19:05")
    # A later run wrote the table and left no record: the older one says nothing about it.
    (lake / f"silver/shop/orders/part-00000-{RUN}.parquet").unlink()
    (lake / f"_runs/silver/shop/orders/20261223T021700/{LATER}.json").unlink()
    write_table(lake, LATER)
    assert record_hash(repository, lake)["unknown"] == f"{FILES_SAY}; {run_records.NO_RECORD}"


def test_a_table_of_several_runs_has_no_single_record(repository, lake):
    write_table(lake, LATER, 1)
    assert record_hash(repository, lake)["unknown"].endswith(run_records.NO_RECORD)


@pytest.mark.parametrize(
    "record",
    [
        "{ not json",
        "[]",
        "null",
        "[" * 100_000,
        json.dumps({"job": JOB}),
        {"columns": None},
        {"columns": [{"name": "order_id"}]},
        {"columns": [{"name": "order_id", "type": "bigint", "source": ["order_id"]}]},
        {"columns": ["order_id"]},
        {"finished_at": None},
        {"finished_at": "yesterday"},
        {"status": "failed"},
    ],
)
def test_a_record_that_is_old_or_broken_gives_no_answer(repository, lake, record):
    write_record(lake, record if isinstance(record, str) else JOB, None)
    if isinstance(record, dict):
        write_record(lake, JOB, {**RESULT, **record})
    found = record_hash(repository, lake)
    assert (found["from"], found["unknown"]) == ([], f"{FILES_SAY}; {run_records.BROKEN}")


def test_a_record_that_does_not_fit_the_job_gives_no_answer(repository, lake):
    other = [{"name": "town", "type": "string", "source": "city"}]
    write_record(lake, JOB, {**RESULT, "columns": other})
    found = record_hash(repository, lake)
    assert "fromRun" not in found
    assert (found["from"], found["unknown"]) == ([], f"{FILES_SAY}; {run_records.BROKEN}")


def fail_below_runs(monkeypatch, action):
    files = Store.files

    def fail(self, path, recursive=False):
        return action() if path.startswith("_runs") else files(self, path, recursive)

    monkeypatch.setattr(Store, "files", fail)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("AWS Error ACCESS_DENIED during GetObject at 10.0.0.1", run_records.NOT_ALLOWED),
        ("AWS Error NETWORK_CONNECTION at 10.0.0.1", run_records.NOT_NOW),
    ],
)
def test_records_that_cannot_be_read_leave_the_rest_of_lineage(repository, lake, monkeypatch, text, why):
    def refuse():
        raise OSError(text)

    fail_below_runs(monkeypatch, refuse)
    content = catalog(repository, lake)
    assert columns(content, ORDERS)["_record_hash"]["unknown"] == f"{FILES_SAY}; {why}"
    assert columns(content, ORDERS)["town"]["from"] == ["bronze-shop-orders.town"]
    assert "10.0.0.1" not in json.dumps(content)


def test_records_that_take_too_long_are_not_waited_for(repository, lake, monkeypatch):
    monkeypatch.setattr(run_records, "DEADLINE", 0.2)
    fail_below_runs(monkeypatch, lambda: time.sleep(2) or [])
    start = time.monotonic()
    assert record_hash(repository, lake)["unknown"].endswith(run_records.NOT_NOW)
    assert time.monotonic() - start < 1.8


def test_nothing_is_read_when_the_files_know_every_column(repository, lake, monkeypatch):
    path = repository / PIPELINE
    path.write_text(path.read_text().replace('{"record_hash": true}', '{"record_hash": false}'))
    (repository / DEFINITIONS / "shop/orders.yaml").write_text(
        (repository / DEFINITIONS / "shop/orders.yaml").read_text()
        + "  - {name: note, type: varchar, description: A note}\n"
    )
    pq.write_table(
        pa.table({name: ["a"] for name in ("order_id", "town", "note")}),
        lake / f"silver/shop/orders/part-00000-{RUN}.parquet",
    )
    fail_below_runs(monkeypatch, lambda: pytest.fail("a record was asked for"))
    assert columns(catalog(repository, lake), ORDERS)["note"]["from"] == ["bronze-shop-orders.note"]


def test_the_same_job_with_other_settings_of_the_run_is_the_same():
    now = json.loads(json.dumps(JOB).replace("the-real-lake", "lake").replace("20261222T021700", "{{ x }}"))
    now["quality"]["results"]["run_id"] = "{{ run_id }}"
    assert same_job(JOB, now)
    assert not same_job(JOB, {**now, "audit": {"record_hash": True, "record_hash_columns": ["town"]}})
    assert not same_job(JOB, {**now, "source": {"path": "s3://lake/bronze/shop/other"}})
