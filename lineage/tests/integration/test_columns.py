"""The column answers, compared with what the engines really wrote."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cli import main, read_bronze_columns
from stack_lineage.lake import LakeDataset
from stack_lineage.model import DIRECT, OutputLineage
from stack_lineage.sources import JobRun, PipelineReader
from stack_lineage.specs import lake_dataset, parse_job

from .conftest import PIPELINE, Clients, Stack


def catalog_of(*jobs: dict[str, Any]) -> LineageCatalog:
    return LineageCatalog([JobRun(str(i), parse_job(job)) for i, job in enumerate(jobs)], read_bronze_columns)


def rows_of(path: str) -> list[dict[str, Any]]:
    return [row for _, table in LakeDataset(lake_dataset(path)).tables() for row in table.to_pylist()]


def silver_output(clients: Clients) -> OutputLineage:
    output = catalog_of(clients.bronze_job, clients.silver_job).output(
        lake_dataset(clients.silver_job["target"]["path"])
    )
    assert output is not None
    return output


def test_the_columns_are_those_of_the_files_the_engine_wrote(clients: Clients) -> None:
    output = silver_output(clients)
    written = LakeDataset(lake_dataset(clients.silver_job["target"]["path"])).columns()
    assert output.is_complete
    assert output.schema == written
    assert list(output.columns) == [column.name for column in written or ()]


def test_bronze_columns_hold_the_values_of_the_source_columns(clients: Clients) -> None:
    output = catalog_of(clients.bronze_job).output(lake_dataset(clients.bronze_job["target"]["path"]))
    assert output is not None
    source = clients.stack.source_rows('SELECT * FROM crm.clients ORDER BY "InternalNote", "ClientID"')
    bronze = sorted(
        rows_of(clients.bronze_job["target"]["path"]), key=lambda r: (r["InternalNote"], r["ClientID"])
    )
    copied = {name: inputs[0].column for name, inputs in output.columns.items() if inputs}
    assert len(copied) == 8
    for name, source_column in copied.items():
        assert [row[name] for row in bronze] == [row[source_column] for row in source]


CHANGED_VALUES = {
    "ClientID": "77",
    "FullName": "Other",
    "EMail": "other@x.com",
    "SignupDate": "2026-06-06",
    "CreditLimit": "11",
    "Country": "PT",
    "InternalNote": "other",
    "UpdatedAt": dt.datetime(2026, 12, 9),
    "_source": "other",
    "_ingested_at": dt.datetime(2026, 12, 9, tzinfo=dt.UTC),
}


def run_on_one_row(clients: Clients, folder: Path, row: dict[str, Any], schema: pa.Schema) -> dict[str, Any]:
    (folder / "bronze").mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist([row], schema), folder / "bronze/part-0.parquet")
    job = copy.deepcopy(clients.silver_job)
    job["source"]["path"] = str(folder / "bronze")
    job["target"]["path"] = str(folder / "silver")
    job["quality"]["quarantine"]["path"] = str(folder / "quarantine")
    result = clients.stack.silver(job)
    assert result["rows_out"] == 1
    (silver_row,) = rows_of(job["target"]["path"])
    return silver_row


def columns_made_from(bronze_column: str, output: OutputLineage) -> set[str]:
    pairs = [(name, found) for name, inputs in output.columns.items() for found in inputs]
    return {name for name, found in pairs if found.column == bronze_column and found.how.type == DIRECT}


def test_changing_one_bronze_column_changes_exactly_the_columns_that_name_it(
    clients: Clients, tmp_path: Path
) -> None:
    """The claim itself, tested on the engine: a value depends on its inputs and on nothing else."""
    dataset = LakeDataset(lake_dataset(clients.bronze_job["target"]["path"]))
    ((_, table),) = dataset.tables()
    row = next(row for row in table.to_pylist() if row["InternalNote"] == "kept")
    before = run_on_one_row(clients, tmp_path / "before", row, table.schema)
    output = silver_output(clients)
    for column, value in CHANGED_VALUES.items():
        after = run_on_one_row(clients, tmp_path / column, {**row, column: value}, table.schema)
        changed = {name for name in before if before[name] != after[name]} - {"_silver_processed_at"}
        assert changed == columns_made_from(column, output), column
    assert set(CHANGED_VALUES) == set(table.column_names)


def test_the_row_columns_are_those_that_can_remove_a_row(clients: Clients) -> None:
    output = silver_output(clients)
    assert {(found.column, found.how.subtype) for found in output.row_inputs} == {
        ("UpdatedAt", "FILTER"),
        ("Country", "FILTER"),
        ("ClientID", "FILTER"),
        ("SignupDate", "FILTER"),
        ("CreditLimit", "FILTER"),
        ("EMail", "FILTER"),
        ("ClientID", "WINDOW"),
        ("UpdatedAt", "WINDOW"),
    }


@pytest.fixture(scope="module")
def lake_daily_orders(stack: Stack) -> tuple[Stack, list[str]]:
    """The two `orders` jobs of the real pipeline, with the lake on local disk."""
    variables = {
        "lake_bronze_uri": stack.path("bronze"),
        "lake_silver_uri": stack.path("silver"),
        "lake_quarantine_uri": stack.path("quarantine"),
    }
    runs = {run.label.split(".")[-1]: run for run in PipelineReader(variables).read(PIPELINE)}
    for task, engine in (("bronze_orders", stack.bronze), ("silver_orders", stack.silver)):
        job = runs[task].job
        assert job is not None
        engine(dict(job.raw))
    arguments = ["--pipeline", str(PIPELINE), "--read-lake"]
    return stack, [*arguments, *(f"--var={name}={value}" for name, value in variables.items())]


def test_lake_daily_orders_is_complete(lake_daily_orders: tuple[Stack, list[str]]) -> None:
    stack, arguments = lake_daily_orders
    variables = dict(a.removeprefix("--var=").split("=", 1) for a in arguments if a.startswith("--var="))
    catalog = LineageCatalog(PipelineReader(variables).read(PIPELINE), read_bronze_columns)
    dataset = lake_dataset(stack.path("silver/commerce/orders"))
    output = catalog.output(dataset)
    assert output is not None and output.is_complete
    assert output.schema == LakeDataset(dataset).columns()
    assert len(output.columns["_record_hash"]) == 26


def test_the_command_follows_a_column_to_the_source(
    lake_daily_orders: tuple[Stack, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    stack, arguments = lake_daily_orders
    assert main(["columns", "silver.commerce.orders", "coupon_code", *arguments]) == 0
    lines = capsys.readouterr().out.splitlines()
    table = "postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders"
    assert lines[:3] == [
        f"file{stack.path('silver/commerce/orders')}  coupon_code",
        f"  <- file{stack.path('bronze/commerce/orders')}  coupon_code"
        "  [transformation: trim, empty_to_null]",
        f"     <- {table}  coupon_code  [unchanged]",
    ]
