"""The registration against a real Trino: what people see after each kind of change."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import register_tables
from lake import ANALYTICS, definition, git_definitions
from register_tables import Trino, TrinoError

pytestmark = pytest.mark.integration
COLUMNS = {"day": "date", "units": "bigint", "amount": "decimal(18,2)"}
SCHEMA = pa.schema({"day": pa.date32(), "units": pa.int64(), "amount": pa.decimal128(18, 2)})
ROWS = [
    {"day": date(2026, 5, 10), "units": 2, "amount": Decimal("10.50")},
    {"day": date(2026, 5, 11), "units": 3, "amount": Decimal("20.00")},
]
TOTALS = "SELECT sum(units), sum(amount) FROM lake.gold_shop.sales"


class Lake:
    """Writes gold files and registers definitions, the way the cluster does."""

    def __init__(self, s3, bucket, trino_url, folder):
        self._s3, self._bucket, self._url, self._folder = s3, bucket, trino_url, folder

    def write(self, table, rows, schema):
        body = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows, schema), body)
        key = f"gold/shop/{table}/part-00000.parquet"
        self._s3.put_object(Bucket=self._bucket, Key=key, Body=body.getvalue())

    def files(self, prefix="gold/"):
        found = self._s3.list_objects_v2(Bucket=self._bucket, Prefix=prefix).get("Contents", [])
        return sorted(item["Key"] for item in found)

    def register(self, definitions):
        """The result line of the job, run as its own process like in the pod."""
        file: Path = self._folder / "tables.json"
        file.write_text(json.dumps(definitions))
        lake = {"TRINO_URL": self._url, "LAKE_GOLD_URI": f"s3://{self._bucket}/gold"}
        lake["LAKE_SILVER_URI"] = f"s3://{self._bucket}/silver"
        job = subprocess.run(
            [sys.executable, "-I", ANALYTICS / "jobs/register_tables.py", file],
            env={**os.environ, **lake},
            capture_output=True,
            text=True,
            check=False,
        )
        assert job.returncode == 0, job.stdout + job.stderr
        return json.loads(job.stdout)


@pytest.fixture
def lake(s3, bucket, trino_url, tmp_path):
    lake = Lake(s3, bucket, trino_url, tmp_path)
    lake.write("sales", ROWS, SCHEMA)
    lake.register({"gold/shop/sales": definition(COLUMNS)})
    return lake


@pytest.fixture
def query(trino_url, monkeypatch):
    """Ask Trino as somebody who opens a dashboard."""
    monkeypatch.setattr(register_tables, "USER", "metabase")
    return Trino(trino_url).query


def test_running_it_again_changes_nothing(lake, query):
    again = lake.register({"gold/shop/sales": definition(COLUMNS)})
    assert again == {"status": "ok", "tables": {"gold_shop.sales": "unchanged"}, "unreadable": {}}
    assert query(TOTALS) == [[5, "30.50"]]


def test_the_definitions_in_git_are_registered_once_and_need_no_files(lake, query):
    definitions = git_definitions()
    first, second = lake.register(definitions), lake.register(definitions)
    names = {path.replace("/", "_", 1).replace("/", ".") for path in definitions}
    assert first["tables"] == {**dict.fromkeys(names, "created"), "gold_shop.sales": "dropped"}
    assert second["tables"] == dict.fromkeys(names, "unchanged")
    assert query("SELECT count(*) FROM lake.gold_commerce.daily_sales") == [[0]]
    comments = "SELECT comment FROM lake.information_schema.columns WHERE table_name = 'daily_sales'"
    described = [[column["description"]] for column in definitions["gold/commerce/daily_sales"]["columns"]]
    assert query(comments) == described


def test_a_list_of_texts_is_a_type_that_trino_prints_the_same_way(lake, query):
    labels = {"gold/shop/labels": definition({"id": "bigint", "tags": "array(varchar)"})}
    schema = pa.schema({"id": pa.int64(), "tags": pa.list_(pa.string())})
    lake.write("labels", [{"id": 1, "tags": ["new", "vip"]}], schema)
    assert lake.register(labels)["tables"]["gold_shop.labels"] == "created"
    assert lake.register(labels)["tables"] == {"gold_shop.labels": "unchanged"}
    assert query("SELECT tags FROM lake.gold_shop.labels") == [[["new", "vip"]]]


def test_a_new_column_is_empty_until_the_files_have_it(lake, query):
    result = lake.register({"gold/shop/sales": definition({**COLUMNS, "orders": "bigint"})})
    assert result["tables"] == {"gold_shop.sales": "replaced"}
    assert query("SELECT sum(units), sum(orders) FROM lake.gold_shop.sales") == [[5, None]]
    with_orders = [{**row, "orders": 1} for row in ROWS]
    lake.write("sales", with_orders, SCHEMA.append(pa.field("orders", pa.int64())))
    assert query("SELECT sum(units), sum(orders) FROM lake.gold_shop.sales") == [[5, 2]]


def test_a_changed_type_is_reported_until_the_files_have_it(lake, query):
    """Trino reads a few types as the defined one (an integer as text), and refuses the rest."""
    result = lake.register({"gold/shop/sales": definition({**COLUMNS, "units": "decimal(18,2)"})})
    assert result["tables"] == {"gold_shop.sales": "replaced"}
    assert "units" in result["unreadable"]["gold_shop.sales"]
    with pytest.raises(TrinoError, match="units"):
        query(TOTALS)
    assert query("SELECT sum(amount) FROM lake.gold_shop.sales") == [["30.50"]], (
        "the other columns still work"
    )
    halves = [{**row, "units": Decimal("1.50")} for row in ROWS]
    lake.write("sales", halves, SCHEMA.set(1, pa.field("units", pa.decimal128(18, 2))))
    assert query(TOTALS) == [["3.00", "30.50"]]


def test_a_removed_table_goes_and_its_files_stay(lake, query):
    lake.write("returns", ROWS, SCHEMA)
    both = {"gold/shop/sales": definition(COLUMNS), "gold/shop/returns": definition(COLUMNS)}
    lake.register(both)
    files = lake.files()
    result = lake.register({"gold/shop/sales": definition(COLUMNS)})
    assert result["tables"] == {"gold_shop.sales": "unchanged", "gold_shop.returns": "dropped"}
    with pytest.raises(TrinoError, match="does not exist"):
        query("SELECT * FROM lake.gold_shop.returns")
    assert lake.files() == files
    assert lake.register(both)["tables"]["gold_shop.returns"] == "created"
    assert query("SELECT count(*) FROM lake.gold_shop.returns") == [[2]]


def test_the_next_gold_run_is_visible_at_once(lake, query):
    assert query(TOTALS) == [[5, "30.50"]]
    lake.write("sales", ROWS[:1], SCHEMA)
    assert query(TOTALS) == [[2, "10.50"]]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO lake.gold_shop.sales (units) VALUES 1",
        "DELETE FROM lake.gold_shop.sales",
        "DROP TABLE lake.gold_shop.sales",
        "ALTER TABLE lake.gold_shop.sales ADD COLUMN extra bigint",
        "CREATE TABLE lake.gold_shop.copy AS SELECT * FROM lake.gold_shop.sales",
        "CREATE SCHEMA lake.other",
        "DROP SCHEMA lake.gold_shop CASCADE",
    ],
)
def test_people_only_read(lake, query, statement):
    files = lake.files(prefix="")
    with pytest.raises(TrinoError, match="Access Denied"):
        query(statement)
    assert lake.files(prefix="") == files


def test_the_job_cannot_change_rows_either(lake, trino_url):
    for statement in (
        "INSERT INTO lake.gold_shop.sales (units) VALUES 1",
        "DELETE FROM lake.gold_shop.sales",
    ):
        with pytest.raises(TrinoError, match="Access Denied"):
            Trino(trino_url).query(statement)
