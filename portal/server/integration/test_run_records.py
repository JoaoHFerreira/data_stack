"""Lineage with the run records of the real jobs, read from MinIO with the key of the portal.

The jobs are the ones of commerce__lake_daily, as they are in the repository. duckdb-silver runs both and
writes the tables and the records itself.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest
from stack_lineage.sources import PipelineReader

from conftest import answered
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.known import connections

# The lake with the user and the policy file of the chart: the same as for the lake itself.
from test_lake import ADMIN, ROOT, filesystem, lake, settings  # noqa: F401

PIPELINE = "airflow/dags/domains/commerce/lake_daily.yaml"
TABLES = ("orders", "products")
ADDRESS = ("shipping_address_id", "billing_address_id", "ship_to_city", "ship_to_postal_code")
NOT_COPIED = {"metadata", "notes", *ADDRESS}  # personal, and nothing uses them


def read_job(task) -> dict:
    runs = PipelineReader().read(ROOT / PIPELINE)
    return next(run.job.raw for run in runs if run.label.endswith(f".{task}"))


def bronze_columns(name) -> list[str]:
    """The columns that the job copies; for a table that it copies whole, those of the definition."""
    source = read_job(f"bronze_{name}")["source"]
    if "query" in source:
        columns = re.fullmatch(r"SELECT (.+?) FROM \S+", " ".join(source["query"].split()))[1]
        return columns.split(", ")
    tables = read_catalog(ROOT)["tables"]
    table = next(table for table in tables if table["id"] == f"silver-commerce-{name}")
    return [column["name"] for column in table["columns"] if not column["name"].startswith("_")]


def write_bronze(address, name) -> None:
    """One row with every column that the bronze job writes."""
    names = bronze_columns(name)
    row = dict.fromkeys(names, "ABC-123456")
    numbers = {column: 1 for column in names if column.endswith("_id")}
    now = datetime.now(UTC)
    more = {"_ingested_at": now, "_source": "postgres://db:5432/commerce/sales.orders"}
    if name == "orders":
        more |= {"grand_total": Decimal("1.00"), "placed_at": now, "updated_at": now}
    else:
        more["unit_weight_kg"] = Decimal("1.000")
    content = pa.table({column: [value] for column, value in {**row, **numbers, **more}.items()})
    path = f"lake/bronze/commerce/{name}/part-0.parquet"
    pq.write_table(content, path, filesystem=filesystem(address, ADMIN))


def run_silver(address, name) -> None:
    text = json.dumps(read_job(f"silver_{name}"))
    text = text.replace("{{ ts_nodash }}", "20261222T021700").replace("{{ run_id }}", "scheduled")
    env = {
        **{key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"},
        "AWS_ACCESS_KEY_ID": ADMIN[0],
        "AWS_SECRET_ACCESS_KEY": ADMIN[1],
        "AWS_ENDPOINT_URL_S3": f"http://{address}",
        "AWS_ALLOW_HTTP": "true",
    }
    engine = ["uv", "run", "--quiet", "--directory", str(ROOT / "processors/duckdb/silver"), "duckdb-silver"]
    result = subprocess.run(
        [*engine, "--job-json", text], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(scope="module")
def commerce(lake):  # noqa: F811
    for name in TABLES:
        write_bronze(lake, name)
        run_silver(lake, name)
    return lake


def unknown_columns(content) -> dict[str, str]:
    return {
        f"{table['id']}.{column['name']}": column["unknown"]
        for table in content["tables"]
        for column in table["columns"]
        if column.get("unknown") and "lake" in table
    }


def record_hash(content, name):
    table = next(table for table in content["tables"] if table["id"] == f"silver-commerce-{name}")
    return next(column for column in table["columns"] if column["name"] == "_record_hash")


def read(address, root=ROOT):
    content = add_connections(read_catalog(root), connections(settings(address), root))
    assert {"lake", "lineage"} <= set(answered(content))
    return content


def test_every_column_of_the_tables_in_the_lake_has_an_answer(commerce):
    without = [tool for tool in connections(settings(commerce), ROOT) if tool.kind != "lineage"]
    without += [tool for tool in connections({}, ROOT) if tool.kind == "lineage"]
    before = unknown_columns(add_connections(read_catalog(ROOT), without))
    # Bronze copies the products whole. Of the orders the job names every column, so nothing is unknown.
    assert set(before) == {"silver-commerce-products._record_hash"}

    content = read(commerce)
    assert unknown_columns(content) == {}
    for name in TABLES:
        assert f"bronze-commerce-{name}.updated_at" in record_hash(content, name)["from"]
    answered_at = datetime.fromisoformat(record_hash(content, "products")["fromRun"])
    assert datetime.now(UTC) - answered_at < timedelta(minutes=10)
    # The hash is made of every column, so this is the whole row that silver got.
    hashed = {column.rpartition(".")[2] for column in record_hash(content, "orders")["from"]}
    assert set(bronze_columns("orders")) <= hashed and not NOT_COPIED & hashed
    assert "bronze_reader" not in json.dumps(content) and "svc.cluster.local" not in json.dumps(content)


def test_a_job_that_was_changed_after_its_run(commerce, tmp_path):
    for folder in ("airflow/dags", "analytics/tables", "k8s/charts/kafka", "cdc/connectors"):
        shutil.copytree(ROOT / folder, tmp_path / folder, symlinks=True)
    for file in ("k8s/charts/cdc-applier/values.yaml", "docs/business-rules.md"):
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / file, tmp_path / file)
    path = tmp_path / PIPELINE
    before = path.read_text()
    job = before.index("- task_id: silver_products")
    after = before[:job] + before[job:].replace('"empty_to_null": true', '"empty_to_null": false', 1)
    assert after != before
    path.write_text(after)
    content = read(commerce, tmp_path)
    changed = record_hash(content, "products")
    assert changed["from"] == [] and "fromRun" not in changed
    assert "the job was changed after its last run" in changed["unknown"]
    # The record of the orders still counts: without it nobody knows whether created_at is text.
    assert steps(content, "orders")["created_at"] == "empty text becomes no value"


def test_the_key_reads_the_records_of_clean_tables_only(commerce):
    admin = filesystem(commerce, ADMIN)
    pq.write_table(pa.table({"a": [1]}), "lake/_runs/bronze/commerce/x.parquet", filesystem=admin)
    reader = filesystem(commerce, tuple(settings(commerce).values())[2:])
    with pytest.raises(OSError, match="ACCESS_DENIED"):
        reader.open_input_file("lake/_runs/bronze/commerce/x.parquet").read()
    records = reader.get_file_info(pafs.FileSelector("lake/_runs/silver", recursive=True))
    record = next(info.path for info in records if info.is_file)
    assert b'"run_id"' in reader.open_input_file(record).read()
    with pytest.raises(OSError, match="ACCESS_DENIED"):
        reader.delete_file(record)


def steps(content, name) -> dict[str, str]:
    table = next(table for table in content["tables"] if table["id"] == f"silver-commerce-{name}")
    return {column["name"]: column["how"] for column in table["columns"] if "how" in column}


def test_what_was_done_to_text_is_known_while_raw_holds_the_same_load(commerce):
    """The job empties every text column. In the raw files of these tests, `created_at` is one."""
    known = steps(read(commerce), "orders")
    assert (known["order_id"], known["updated_at"]) == ("changed to the type bigint", "unchanged")
    assert known["created_at"] == "empty text becomes no value"
    assert not any("if it is text" in how for name in TABLES for how in steps(read(commerce), name).values())

    write_bronze(commerce, "orders")
    unsure = steps(read(commerce), "orders")
    assert unsure["created_at"] == "maybe changed: if it is text: empty text becomes no value"
    assert "if it is text" in unsure["order_id"]
    run_silver(commerce, "orders")
    assert steps(read(commerce), "orders") == known
