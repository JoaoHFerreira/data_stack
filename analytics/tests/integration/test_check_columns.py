"""The column check on what the real jobs write: `order_items`, copied whole, and a table of the CDC applier.

The jobs are those of lake_daily.yaml, run by duckdb-bronze and duckdb-silver on a lake on disk. Only the
connection of bronze is replaced, by a DuckDB file, as in the tests of lineage/. The check itself runs in
the environment of duckdb-silver, because that is the image in which the pipeline runs it.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import KEYS

from check_columns import DeltaTables, Lake, read_definitions
from lake import ANALYTICS

pytestmark = pytest.mark.integration

ROOT = ANALYTICS.parent
PIPELINE = ROOT / "airflow/dags/domains/commerce/lake_daily.yaml"
FILE_AS_SOURCE = ROOT / "lineage/tests/integration/duckdb_file_bronze.py"
VARIABLE = re.compile(r"\{\{ var\.value\.get\('\w+', '([^']*)'\) \}\}")
ITEMS = ("bronze.commerce.order_items", "silver.commerce.order_items")
# A column of the source that the silver job leaves out, so that no definition has it. No job of the pipeline
# needs `exclude` today, so the test adds it to the silver job.
LEFT_OUT = {"gift_note": "varchar"}
FIRST, SECOND, THIRD = "20261219T021700", "20261220T021700", "20261221T021700"


def in_project(project, *command, **environment):
    """Runs a command in the environment of another component, and gives what it prints."""
    settings = {
        key: value
        for key, value in os.environ.items()
        if key not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    }
    process = subprocess.run(
        ["uv", "run", "--quiet", "--frozen", "--project", str(ROOT / project), *map(str, command)],
        capture_output=True,
        text=True,
        check=False,
        env=settings | environment,
    )
    assert process.returncode == 0, process.stderr
    return process.stdout


class OrderItems:
    """The source table, and the two jobs of the pipeline that bring it to silver."""

    def __init__(self, folder):
        self._source = folder / "source.duckdb"
        self.lake = folder / "lake"
        definition = yaml.safe_load((ANALYTICS / "tables/silver/commerce/order_items.yaml").read_text())
        columns = {c["name"]: c["type"] for c in definition["columns"] if not c["name"].startswith("_")}
        columns |= LEFT_OUT
        listed = ", ".join(f"{name} {kind}" for name, kind in columns.items())
        self.sql(f"CREATE SCHEMA sales; CREATE TABLE sales.order_items ({listed})")
        self.sql(
            "INSERT INTO sales.order_items (order_item_id, order_id, line_number, product_id, quantity, "
            "unit_price, discount_amount, line_total, updated_at) "
            "VALUES (1, 7, 1, 3, 2, 5, 0, 10, '2026-12-01')"
        )

    def sql(self, statement):
        program = "import duckdb, sys; duckdb.connect(sys.argv[1]).execute(sys.argv[2])"
        in_project("processors/duckdb/bronze", "python", "-c", program, self._source, statement)

    def run(self, run):
        """What the DAG run does for this table."""
        password = {"SOURCE_DB_PASSWORD": "unused"}
        bronze = ("python", FILE_AS_SOURCE, self._source, "--job-json", self._job("bronze_order_items", run))
        in_project("processors/duckdb/bronze", *bronze, **password)
        silver = ("duckdb-silver", "--job-json", self._job("silver_order_items", run))
        in_project("processors/duckdb/silver", *silver)

    def _job(self, task_id, run):
        tasks = yaml.safe_load(PIPELINE.read_text())["tasks"]
        (task,) = [task for task in tasks if task["task_id"] == task_id]
        text = VARIABLE.sub(r"\1", task["arguments"][1])
        text = text.replace("{{ ts_nodash }}", run).replace("{{ run_id }}", run)
        job = json.loads(text.replace("s3://lake", str(self.lake)))
        if task_id.startswith("silver_"):
            job["transform"]["exclude"] = list(LEFT_OUT)
        return json.dumps(job)


@pytest.fixture(scope="module")
def items(tmp_path_factory):
    return OrderItems(tmp_path_factory.mktemp("items"))


def check(*options, definitions=ANALYTICS / "tables", **environment):
    """The report, by table."""
    command = ("python", "-I", ANALYTICS / "jobs/check_columns.py", definitions, "--domain", "commerce")
    report = json.loads(in_project("processors/duckdb/silver", *command, *options, **environment))
    return {table["table"]: table for table in report["tables"]}


def test_a_column_added_to_the_source_is_reported_by_the_run_that_brings_it(items):
    items.run(FIRST)
    before = check("--lake", items.lake, "--run", FIRST)
    assert [before[table]["status"] for table in ITEMS] == ["described", "described"]
    assert sorted(before[ITEMS[0]]["left_out"]) == sorted(LEFT_OUT)
    assert before["silver.commerce.products"]["status"] == "unknown", "its job did not run here"

    items.sql("ALTER TABLE sales.order_items ADD COLUMN customer_phone VARCHAR")
    items.sql("ALTER TABLE sales.order_items ADD COLUMN gift_points INTEGER")
    items.run(SECOND)
    after = check("--lake", items.lake, "--run", SECOND)
    for table in ITEMS:
        new = [{"name": "customer_phone", "type": "string"}, {"name": "gift_points", "type": "int"}]
        assert (after[table]["new"], after[table]["sounds_personal"]) == (new, ["customer_phone"])
        assert after[table]["missing"] == []


def test_a_renamed_column_is_one_new_and_one_missing(items):
    items.sql("ALTER TABLE sales.order_items RENAME COLUMN product_name TO item_name")
    items.run(THIRD)
    silver = check("--lake", items.lake, "--run", THIRD)["silver.commerce.order_items"]
    assert "item_name" in [column["name"] for column in silver["new"]]
    assert silver["missing"] == ["product_name"]


def test_the_check_of_the_pipeline_on_s3(items, bucket, s3, s3_endpoint, tmp_path):
    """With the settings that the pod gets from lake-config, and the report kept in the lake."""
    items.run("20261222T021700")
    settings = KEYS | {
        "AWS_ENDPOINT_URL_S3": s3_endpoint,
        "LAKE_BUCKET": bucket,
        "LAKE_SILVER_URI": f"s3://{bucket}/silver",
        "LAKE_QUALITY_URI": f"s3://{bucket}/quality",
    }
    for file in (items.lake / "_runs").rglob("*.json"):
        s3.upload_file(str(file), bucket, file.relative_to(items.lake).as_posix())
    printed = check("--run", "20261222T021700", "--save", **settings)
    assert printed["silver.commerce.order_items"]["status"] == "differs"
    kept = s3.get_object(Bucket=bucket, Key="quality/columns/commerce/20261222T021700.json")
    assert {table["table"]: table for table in json.load(kept["Body"])["tables"]} == printed


@pytest.mark.parametrize("last", [[], ["--checkpoint"]], ids=["commits", "checkpoint"])
def test_a_column_that_cdc_adds_by_itself(tmp_path, last):
    """The sink of the applier writes the table; its log ends in commits or in a checkpoint."""
    lake, definitions = tmp_path / "lake", tmp_path / "tables.json"
    apply_change = ("python", Path(__file__).with_name("cdc_table.py"), lake / "silver/sales/customers")

    def finding(described):
        definitions.write_text(json.dumps(described))
        (found,) = check("--lake", lake, definitions=definitions).values()
        return found

    in_project("cdc/applier", *apply_change, "nickname")
    undescribed = finding({"gold/any/table": {"columns": []}})
    assert (undescribed["status"], undescribed["new"]) == ("not_described", [])

    today = DeltaTables(Lake({}, str(lake))).columns("sales/customers")
    added = [column.name for column in today if column.name not in ("id", "nickname")]
    lines = read_definitions(ANALYTICS / "tables")["silver/sales/order_items"]["columns"]
    assert added == [column["name"] for column in lines if column["name"].startswith("_")]
    customers = {"silver/sales/customers": {"columns": [{"name": column.name} for column in today]}}
    assert finding(customers)["status"] == "described"

    in_project("cdc/applier", *apply_change, *last, "nickname", "birth_date")
    found = finding(customers)
    assert (found["kind"], found["new"]) == ("cdc", [{"name": "birth_date", "type": "string"}])
    assert (found["missing"], found["sounds_personal"]) == ([], ["birth_date"])
