"""The table definitions of analytics/tables against the files the gold jobs of the pipeline write.

Whoever reads gold trusts the definitions: a name or a type that is only right there gives empty
columns or failing queries, long after the job was green.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from commerce import QUERIES, SCHEMAS, Shop
from helpers import run, stored

ROOT = Path(__file__).resolve().parents[5]
DEFINITIONS = ROOT / "analytics/tables"
GOLD = DEFINITIONS / "gold/commerce"
PIPELINE = ROOT / "airflow/dags/domains/commerce/lake_daily.yaml"
BUSINESS_RULES = ROOT / "docs/business-rules.md"
TABLES = sorted(path.stem for path in QUERIES.glob("*.sql"))
NUMBERS = ("integer", "bigint", "double", "decimal")
TYPES = {
    pa.string(): "varchar",
    pa.int32(): "integer",
    pa.int64(): "bigint",
    pa.float64(): "double",
    pa.bool_(): "boolean",
    pa.date32(): "date",
    pa.timestamp("us", tz="UTC"): "timestamp",
}


def definition(table: str) -> dict[str, Any]:
    return yaml.safe_load((GOLD / f"{table}.yaml").read_text())


def defined_columns(table: str) -> list[tuple[str, str]]:
    return [(column["name"], column["type"]) for column in definition(table)["columns"]]


def pipeline_job(table: str, lake: Path) -> dict[str, Any]:
    """The job of the pipeline as Airflow renders it, with a local folder in the place of the lake."""
    tasks = {task["task_id"]: task for task in yaml.safe_load(PIPELINE.read_text())["tasks"]}
    text = tasks[f"gold_{table}"]["arguments"][1]
    text = re.sub(r"{% set query %}.*?{% endset %}", "", text)
    text = text.replace("{{ query | tojson }}", json.dumps((QUERIES / f"{table}.sql").read_text()))
    text = text.replace("{{ run_id }}", "one-run")
    job = json.loads(re.sub(r"{{ var\.value\.get\('\w+', 's3://lake/(\w+)'\) }}", rf"{lake}/\1", text))
    assert "{{" not in json.dumps(job)
    return job


def small_shop() -> Shop:
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "10.00", "0"))
    shop.refund(1, "3.00", "2026-05-11T12:00")
    shop.shipment("2026-05-01T00:00", "2026-05-03T00:00", "2026-05-03")
    return shop


def written_columns(table: str, lake: Path) -> list[tuple[str, str]]:
    """Run the pipeline's job and read the names and types from the Parquet file it wrote."""
    job = pipeline_job(table, lake)
    shop = small_shop()
    for name, location in job["inputs"].items():
        folder = Path(location["path"])
        folder.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(shop.rows[name], SCHEMAS[name]), folder / "part-00000-a.parquet")
    code, result = run(job)
    assert code == 0, result
    schema = pq.read_schema(Path(job["target"]["path"]) / result["files"][0])
    return [(field.name, _type_name(field.type)) for field in schema]


def _type_name(kind: pa.DataType) -> str:
    if pa.types.is_decimal(kind):
        return f"decimal({kind.precision},{kind.scale})"
    return TYPES[kind]


def test_every_gold_table_has_a_definition_and_no_definition_is_left_over():
    assert sorted(path.stem for path in GOLD.glob("*.yaml")) == TABLES
    files = {path.parent for path in (DEFINITIONS / "gold").rglob("*.*")}
    assert files == {GOLD}, "one folder per layer and domain"


@pytest.mark.parametrize("table", TABLES)
def test_the_definition_is_what_the_job_writes(table, tmp_path):
    assert defined_columns(table) == written_columns(table, tmp_path)
    assert definition(table)["keys"] == pipeline_job(table, tmp_path)["keys"]


def test_the_jobs_of_the_pipeline_store_what_each_of_their_rules_found(tmp_path):
    for table in TABLES:
        written_columns(table, tmp_path)
    results = stored(tmp_path / "quality/gold")
    assert {(row["run_id"], row["status"]) for row in results} == {("one-run", "ok")}
    rules = {name: {row["rule"] for row in results if row["target"].endswith(f"/{name}")} for name in TABLES}
    assert {"unique:day,currency,channel,country", "discount_within_gross"} <= rules["daily_sales"]
    assert {"range:units", "not_null:sku", "not_null:category"} <= rules["product_sales"]
    assert {"not_null:month", "delivered_within_shipments"} <= rules["delivery_performance"]


@pytest.mark.parametrize("table", TABLES)
def test_the_definition_says_what_it_means_and_who_owns_it(table):
    content = definition(table)
    assert set(content) == {"description", "owner", "keys", "columns"}
    assert content["description"].strip()
    assert content["owner"].strip()
    for column in content["columns"]:
        assert set(column) == {"name", "type", "description"}, column
        assert column["description"].strip(), column


def explained_columns(table: str) -> set[str]:
    """The columns that docs/business-rules.md explains: first cell of the rows of the table's section."""
    text = BUSINESS_RULES.read_text()
    section = re.split(r"^### ", text.split(f"\n### `{table}`", 1)[1], maxsplit=1, flags=re.M)[0]
    cells = re.findall(r"^\| (`.+?) \|", section, re.M)
    return {name for cell in cells for name in re.findall(r"`(\w+)`", cell)}


@pytest.mark.parametrize("table", TABLES)
def test_the_business_rules_explain_the_same_columns(table):
    explained = explained_columns(table)
    assert explained, "the section has no table of columns any more: update this test"
    names = {name for name, _ in defined_columns(table)}
    numbers = {name for name, kind in defined_columns(table) if kind.startswith(NUMBERS)}
    assert explained <= names, "a column of the business rules that the table does not have"
    assert numbers - set(definition(table)["keys"]) <= explained, (
        "a measure that the business rules do not explain"
    )
