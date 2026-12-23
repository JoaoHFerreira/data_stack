"""The lake on S3, with the settings of the ``lake-config`` ConfigMap (AWS variables)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from moto.server import ThreadedMotoServer
from pyarrow import fs

from stack_lineage.cli import main
from stack_lineage.lake import LakeDataset
from stack_lineage.model import Column
from stack_lineage.sources import PipelineReader
from stack_lineage.specs import lake_dataset

from .conftest import PIPELINE, Stack
from .live_lake import KAFKA_VALUES, LiveLake, Topic

TS_NODASH = "20261221T021700"


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = ThreadedMotoServer(port=0)
    server.start()
    host, port = server.get_host_and_port()
    settings = {
        "AWS_ENDPOINT_URL_S3": f"http://{host}:{port}",
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
        "AWS_REGION": "us-east-1",
        "AWS_ALLOW_HTTP": "true",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    yield settings["AWS_ENDPOINT_URL_S3"]
    server.stop()


@pytest.fixture
def filesystem(endpoint: str) -> fs.S3FileSystem:
    host = endpoint.removeprefix("http://")
    return fs.S3FileSystem(endpoint_override=host, scheme="http", allow_bucket_creation=True)


def test_reads_the_columns_of_a_bucket(filesystem: fs.S3FileSystem) -> None:
    filesystem.create_dir("lake/bronze/t/day=1")
    pq.write_table(pa.table({"a": [1]}), "lake/bronze/t/day=1/part-0.parquet", filesystem=filesystem)
    dataset = LakeDataset(lake_dataset("s3://lake/bronze/t"))
    assert dataset.columns() == (Column("a", "bigint"), Column("day", "string"))
    ((_, table),) = dataset.tables()
    assert table.to_pylist() == [{"a": 1, "day": "1"}]


def test_a_row_of_lake_daily_with_its_run_records(
    stack: Stack, filesystem: fs.S3FileSystem, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The jobs of the pipeline as they are, except for the engine and the value Airflow fills in.

    Bronze writes to disk and is copied: duckdb-bronze needs a downloaded extension for S3.
    """
    filesystem.create_dir("lake")
    jobs = {run.label.split(".")[-1]: run.job for run in PipelineReader().read(PIPELINE)}
    bronze, silver = (jobs[name] for name in ("bronze_orders", "silver_orders"))
    assert bronze is not None and silver is not None
    text = json.dumps([bronze.raw, silver.raw]).replace("{{ ts_nodash }}", TS_NODASH)
    bronze_job, silver_job = json.loads(text.replace("{{ run_id }}", "scheduled__2026-12-21"))
    result = stack.bronze(json.loads(json.dumps(bronze_job).replace("s3://lake", str(tmp_path))))
    fs.copy_files(str(tmp_path / "bronze"), "lake/bronze", destination_filesystem=filesystem)
    silver_result = stack.silver(silver_job)
    fs.copy_files("lake/_runs", str(tmp_path / "_runs"), source_filesystem=filesystem)
    record = f"_runs/bronze/commerce/orders/{TS_NODASH}/{result['run_id']}.json"
    arguments = ["--pipeline", str(PIPELINE), "--record", str(tmp_path / "_runs"), "--engine", "duckdb"]

    assert main(["row", "silver.commerce.orders", "order_id=42", *arguments]) == 0
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert lines[:3] == [
        "s3://lake/silver/commerce/orders",
        "not in silver: in the quarantine",
        "range:grand_total (quarantine)",
    ]
    assert lines[3].startswith("quarantine: s3://lake/quarantine/commerce/orders: row 0 of part-00000-")
    assert lines[4].startswith("bronze: s3://lake/bronze/commerce/orders: row 41 of part-00000-")
    assert lines[4].endswith(f", run record {tmp_path / record}")
    assert "commerce.sales.orders  order_id = 42" in lines[5]

    assert main(["row", "silver.commerce.orders", "order_id=7", *arguments]) == 0
    record = f"_runs/silver/commerce/orders/{TS_NODASH}/{silver_result['run_id']}.json"
    silver_row = next(line for line in capsys.readouterr().out.splitlines() if "silver: " in line)
    assert silver_row.endswith(f", run record {tmp_path / record}")


def test_a_row_of_a_live_table(
    filesystem: fs.S3FileSystem, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The applier writes to the bucket too; the job names neither the endpoint nor a credential."""
    filesystem.create_dir("lake")
    paths = {
        "target": {"path": "s3://lake/silver/sales/orders", "partition_by": ["city"]},
        "changelog": {"path": "s3://lake/bronze/cdc/sales/orders"},
    }
    live, topic = LiveLake(tmp_path, table_keys=paths), Topic(key=("id", "city"))
    first = [topic.event("c", {"id": key, "city": "São Paulo/BR"}) for key in (1, 2)]
    live.apply(first, [topic.event("d", {"id": 2, "city": "São Paulo/BR"})])
    arguments = ["--cdc", str(live.job_file()), "--connectors", str(KAFKA_VALUES)]
    assert main(["row", "silver.sales.orders", "id=1", *arguments]) == 0
    assert "  id=1, city='São Paulo/BR': in silver\n" in capsys.readouterr().out
    unlogged = live.with_(table_keys={"target": paths["target"]}, logs=False)
    assert main(["row", "silver.sales.orders", "id=2", "--cdc", str(unlogged.job_file())]) == 0
    text = capsys.readouterr().out
    assert "  id=2: not in silver: deleted in the source\n" in text
    assert "source row unknown: it comes from the Kafka topic" in text
