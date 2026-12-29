"""CDC answers, compared with the tables that the applier wrote from change events."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cli import main, read_bronze_columns
from stack_lineage.connectors import read_connectors
from stack_lineage.lake import type_name
from stack_lineage.model import OutputLineage
from stack_lineage.sources import read_cdc_jobs
from stack_lineage.specs import CDC_METADATA

from .conftest import HERE, ROOT, engine_command, engine_environment

APPLIER_VALUES = ROOT / "k8s/charts/cdc-applier/values.yaml"
KAFKA_VALUES = ROOT / "k8s/charts/kafka/values.yaml"
CUSTOMERS = "cdc.sales.commerce_pg.crm.customers"
ORDERS = "cdc.sales.commerce_pg.sales.orders"
SERVER = "postgres://commerce-postgres.sources.svc.cluster.local:5432"
ROW = {"id": 1, "locale": "pt-BR", "CountryCode": "BR", "visits": 3}
COMMITS_AFTER_A_CHECKPOINT = 55  # delta.checkpointInterval is 50


def field(name: str, value: Any) -> dict[str, Any]:
    return {"field": name, "type": "string" if isinstance(value, str) else "int32", "optional": True}


def change(topic: str, offset: int, row: dict[str, Any], op: str = "c") -> dict[str, Any]:
    """A Debezium change event as JsonConverter writes it, with the row in `after`."""
    schema, table = topic.split(".")[-2:]
    row_schema = {"type": "struct", "field": "after", "fields": [field(k, v) for k, v in row.items()]}
    source = {
        "name": "cdc.sales.commerce_pg",
        "db": "commerce",
        "schema": schema,
        "table": table,
        "lsn": offset + 1,
        "ts_ms": 1_700_000_000_000 + offset,
    }
    return {
        "topic": topic,
        "offset": offset,
        "key": {"schema": {"type": "struct"}, "payload": {"id": row["id"]}},
        "value": {
            "schema": {"type": "struct", "fields": [row_schema]},
            "payload": {"op": op, "after": row, "source": source},
        },
    }


def write_values(folder: Path) -> Path:
    """The real values of the chart, with the lake on local disk."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "values.yaml"
    path.write_text(APPLIER_VALUES.read_text().replace("s3://lake", str(folder / "lake")))
    return path


def apply(values: Path, *batches: list[dict[str, Any]]) -> LineageCatalog:
    runs = read_cdc_jobs(values, read_connectors(KAFKA_VALUES))
    job = next(run.job for run in runs if run.job is not None and "commerce_pg" in run.label)
    process = subprocess.run(
        [
            *engine_command("CDC_APPLIER_PYTHON", "cdc/applier", "python"),
            str(HERE / "brokerless_applier.py"),
            "--job-json",
            json.dumps(job.raw),
        ],
        input=json.dumps(batches),
        capture_output=True,
        text=True,
        check=False,
        env=engine_environment(),
    )
    assert process.returncode == 0, process.stderr
    return LineageCatalog(runs, read_bronze_columns)


def output_of(catalog: LineageCatalog, name: str) -> OutputLineage:
    output = catalog.output(catalog.find_dataset(name))
    assert output is not None
    return output


def read_table(values: Path) -> list[dict[str, Any]]:
    """The current files as delta-rs lists them, not this tool."""
    script = "import deltalake, sys; print(*deltalake.DeltaTable(sys.argv[1]).file_uris(), sep='\\n')"
    path = str(values.parent / "lake/silver/sales/customers")
    command = [*engine_command("CDC_APPLIER_PYTHON", "cdc/applier", "python"), "-c", script, path]
    result = subprocess.run(command, capture_output=True, text=True, check=True, env=engine_environment())
    files = result.stdout.splitlines()
    return [row for file in files for row in pq.ParquetFile(file).read().to_pylist()]


def test_every_column_that_the_applier_wrote_has_an_answer(tmp_path: Path) -> None:
    values = write_values(tmp_path)
    output = output_of(apply(values, [change(CUSTOMERS, 0, ROW)]), "silver.sales.customers")
    (row,) = read_table(values)
    assert output.is_complete
    assert [column.name for column in output.schema or ()] == list(row) == list(output.columns)
    generated = {name for name, inputs in output.columns.items() if not inputs}
    assert generated == set(row) - set(ROW) == set(CDC_METADATA)


def test_changing_one_source_column_changes_only_the_column_that_names_it(tmp_path: Path) -> None:
    values = write_values(tmp_path / "before")
    output = output_of(apply(values, [change(CUSTOMERS, 0, ROW)]), "silver.sales.customers")
    (before,) = read_table(values)
    for column, value in {"id": 2, "locale": "en-US", "CountryCode": "PT", "visits": 4}.items():
        folder = write_values(tmp_path / column)
        apply(folder, [change(CUSTOMERS, 0, {**ROW, column: value})])
        (after,) = read_table(folder)
        changed = {name for name in before if before[name] != after[name]} - {"_silver_processed_at"}
        named = {name for name, inputs in output.columns.items() for i in inputs if i.column == column}
        assert changed == named, column


def test_a_new_column_is_found_in_the_log_and_in_a_checkpoint(tmp_path: Path) -> None:
    values = write_values(tmp_path)
    second = {**ROW, "id": 2, "segment": "vip"}
    catalog = apply(values, [change(CUSTOMERS, 0, ROW)], [change(CUSTOMERS, 1, second)])
    assert "segment" in output_of(catalog, "silver.sales.customers").columns
    many = [[change(CUSTOMERS, i, {**second, "id": i})] for i in range(2, COMMITS_AFTER_A_CHECKPOINT)]
    apply(values, *many)
    log = tmp_path / "lake/silver/sales/customers/_delta_log"
    checkpoint = max(log.glob("*.checkpoint.parquet"))
    for commit in log.glob("*.json"):  # what the applier's cleanup does after the retention
        if commit.name[:20] <= checkpoint.name[:20]:
            commit.unlink()
    assert (
        "segment" in output_of(LineageCatalog(catalog._runs, read_bronze_columns), "sales.customers").columns
    )


def test_the_change_log_has_the_columns_that_were_written(tmp_path: Path) -> None:
    values = write_values(tmp_path)
    catalog = apply(values, [change(ORDERS, 0, ROW)])
    log = output_of(catalog, "bronze.cdc.sales.orders")
    (file,) = (tmp_path / "lake/bronze/cdc/sales/orders").glob("_ingest_date=*/*.parquet")
    written = {field.name: type_name(field.type) for field in pq.read_schema(file)}
    assert {column.name: column.type for column in log.schema or ()} == written | {"_ingest_date": "string"}
    assert [i.column for i in log.columns["value"]] == list(ROW)
    assert {gap.column for gap in log.gaps} == {"key"}


def test_the_command_follows_a_cdc_column_to_the_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    values = write_values(tmp_path)
    apply(values, [change(CUSTOMERS, 0, ROW)])
    arguments = ["--cdc", str(values), "--connectors", str(KAFKA_VALUES), "--read-lake"]
    assert main(["columns", "silver.sales.customers", "locale", *arguments]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"file{tmp_path}/lake/silver/sales/customers  locale",
        f"  <- {SERVER}/commerce.crm.customers  locale  [unchanged]",
        "rows: every input row stays",
    ]


def test_an_old_value_of_a_column_that_is_no_longer_sent_has_no_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    values = write_values(tmp_path)
    output = output_of(apply(values, [change(CUSTOMERS, 0, ROW | {"email": "a@x.com"})]), "sales.customers")
    assert "email" in read_table(values)[0] and "email" not in output.columns
    arguments = ["--cdc", str(values), "--connectors", str(KAFKA_VALUES), "--read-lake"]
    assert main(["columns", "silver.sales.customers", "email", *arguments]) == 0
    assert "unknown: the connector does not send this column" in capsys.readouterr().out
