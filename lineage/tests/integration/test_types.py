"""What the tool says about the steps that clean only text, compared with what the engine did.

The engine is the judge: each silver job runs a second time without these steps. A column whose values, or
whose cast failures, are not the same in both runs was cleaned; every other one was not.
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq
import pytest

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cli import ColumnSources, read_bronze_columns
from stack_lineage.lake import LakeDataset
from stack_lineage.sources import JobRun, read_records
from stack_lineage.specs import lake_dataset, parse_job

from .conftest import Stack

# One column of each kind. The texts change when they are cleaned: a space at the end, an empty one.
SOURCE = """
CREATE SCHEMA shop;
CREATE TABLE shop.items AS SELECT * FROM (VALUES
    (1, 'a ',  '',   '5.5', '',    7.25::DECIMAL(10,2), 3::SMALLINT, true,  DATE '2026-12-01',
     TIMESTAMPTZ '2026-12-01 10:00:00+00', '{"a": 1}'::JSON, 1.5::DOUBLE, 'north ', 1::BIGINT),
    (2, ' b',  'x',  '6',   '7',   8.25::DECIMAL(10,2), 4::SMALLINT, false, DATE '2026-12-02',
     TIMESTAMPTZ '2026-12-02 10:00:00+00', ' {"a": 2}'::JSON, 2.5::DOUBLE, 'south', 2::BIGINT)
) AS t(id, name, note, price_text, count_text, price, small, active, day, seen_at, details, weight, area,
       code);
"""
CAST = {
    "price_text": "decimal(10,2)",
    "count_text": "int",
    "price": "decimal(12,2)",
    "small": "int",
    "code": "bigint",
}
CLEANING = {"empty_to_null": True, "null_values": ["5.5", "2026-12-01"], "trim": True}
# The day is the folder of a partition, which silver reads as text, although the source has a date.
TEXT = {"name", "note", "price_text", "count_text", "details", "area", "day"}
TIMES = {"bronze": "ingested_at", "silver": "processed_at"}


class Items:
    """One table, from the source to silver, with the records of its runs."""

    def __init__(self, stack: Stack, partition_by: list[str]):
        self.stack = stack
        source = {
            "type": "postgres",
            "host": "db.test",
            "database": "shop",
            "user": "r",
            "table": "shop.items",
        }
        self.bronze_job: dict[str, Any] = {
            "version": 1,
            "source": source,
            "target": {"path": stack.path("bronze/shop/items"), "partition_by": partition_by},
            "run_log": {"path": stack.path("_runs/bronze/shop/items")},
        }
        self.silver_job: dict[str, Any] = {
            "version": 1,
            "source": {"path": stack.path("bronze/shop/items")},
            "transform": {**CLEANING, "cast": CAST},
            "quality": {"on_cast_error": "null"},
            "target": {"path": stack.path("silver/shop/items")},
            "run_log": {"path": stack.path("_runs/silver/shop/items")},
        }

    def change_source(self, sql: str) -> None:
        with duckdb.connect(str(self.stack.source_file)) as con:
            con.execute(sql)

    def run_silver(self) -> set[str]:
        """The columns that the cleaning steps changed."""
        cleaned = self._silver(self.silver_job)
        job = copy.deepcopy(self.silver_job)
        job["transform"] = {"cast": CAST}
        job["target"]["path"] = self.stack.path("without_cleaning")
        del job["run_log"]
        as_it_was = self._silver(job)
        return {name for name in cleaned if cleaned[name] != as_it_was[name]}

    def _silver(self, job: dict[str, Any]) -> dict[str, Any]:
        result = self.stack.silver(job)
        tables = [table for _, table in LakeDataset(lake_dataset(job["target"]["path"])).tables()]
        rows = sorted((row for table in tables for row in table.to_pylist()), key=lambda row: row["id"])
        failed = {entry["rule"]: entry["violations"] for entry in result["quality"]}
        names = [column["name"] for column in result["columns"] if not column["name"].startswith("_")]
        return {n: ([row[n] for row in rows], failed.get(f"cast_failed:{n}")) for n in names}

    def jobs(self) -> list[JobRun]:
        return [JobRun(job["target"]["path"], parse_job(job)) for job in (self.bronze_job, self.silver_job)]

    def records(self, layer: str) -> list[JobRun]:
        """The oldest first, by the time that has microseconds."""
        found = read_records(Path(self.stack.path(f"_runs/{layer}")))
        return sorted(found, key=lambda run: str((run.result or {})[TIMES[layer]]))

    def answers(self, catalog: LineageCatalog) -> dict[str, bool | None]:
        """Whether the tool says that a column was cleaned; None when it says that it cannot tell."""
        dataset = lake_dataset(self.silver_job["target"]["path"])
        found = {}
        for name in ("id", "name", "note", *CAST, "active", "day", "seen_at", "details", "weight", "area"):
            ((step, _),) = catalog.trace(dataset, name, exists=True).parents
            assert step.column == name
            text = step.how.description
            found[name] = None if "its type is not known" in text else "trim" in text
        return found


@pytest.fixture
def items(tmp_path: Path) -> Items:
    items = Items(Stack(tmp_path), ["day"])
    items.change_source(SOURCE)
    items.stack.bronze(items.bronze_job)
    return items


def with_the_lake(runs: list[JobRun]) -> LineageCatalog:
    sources = ColumnSources(argparse.Namespace(read_lake=True))
    return LineageCatalog(runs, sources.columns, sources.raw_types)


def test_a_known_type_gives_the_answer_that_the_engine_gives(items: Items) -> None:
    assert items.run_silver() == TEXT
    expected = {name: name in TEXT for name in items.answers(LineageCatalog(items.jobs()))}
    assert set(items.answers(LineageCatalog(items.jobs())).values()) == {None}
    assert items.answers(LineageCatalog(items.jobs(), read_bronze_columns)) == expected
    assert items.answers(with_the_lake(items.records("silver"))) == expected
    # The record of the bronze run, for a silver job that was not run: the partition column too.
    assert items.answers(LineageCatalog([*items.records("bronze"), items.jobs()[1]])) == expected
    # A silver record alone has the types after the cast.
    alone = items.answers(LineageCatalog(items.records("silver")))
    assert alone == {name: None if name in CAST else said for name, said in expected.items()}


def test_types_of_another_load_are_no_proof(items: Items) -> None:
    """The source changed its types, and bronze was loaded again: silver is still made of the load before."""
    items.run_silver()
    before = items.answers(with_the_lake(items.records("silver")))
    text = "VARCHAR USING CASE id WHEN 1 THEN '' ELSE '4' END"
    for change in (
        f"price TYPE {text}",
        f"small TYPE {text}",
        "price_text TYPE DECIMAL(10,2)",
        "note TYPE INT USING 3",
    ):
        items.change_source(f"ALTER TABLE shop.items ALTER COLUMN {change}")
    items.stack.bronze(items.bronze_job)
    # Of silver as it is, the record still tells the types of the columns that were not cast.
    assert items.answers(with_the_lake(items.records("silver"))) == {**before, **dict.fromkeys(CAST)}
    # Of the job, for bronze as it is: the files win over the record of the first load.
    now = items.answers(with_the_lake([*items.records("bronze")[:1], items.jobs()[1]]))
    after = (TEXT - {"price_text", "note"}) | {"price", "small"}
    assert items.run_silver() == after
    assert now == {name: name in after for name in now}
    assert items.answers(with_the_lake(items.records("silver"))) == now
    # The first run again, by its record: the files that it wrote are gone.
    first = items.records("silver")[:1]
    assert items.answers(with_the_lake(first)) == {**before, **dict.fromkeys(CAST)}


def test_a_type_with_no_name_in_the_specs_is_not_said_to_be_no_text(items: Items) -> None:
    """The engines do not read a dictionary of texts alike: duckdb leaves it as it is, rust cleans it."""
    items.run_silver()
    dataset = LakeDataset(lake_dataset(items.bronze_job["target"]["path"]))
    for file, table in dataset.tables():
        index = table.schema.get_field_index("name")
        encoded = table.set_column(index, "name", table["name"].dictionary_encode()).drop_columns(["day"])
        pq.write_table(encoded, Path(dataset.dataset.name) / file.path)
    assert "name" not in items.run_silver()
    assert items.answers(LineageCatalog(items.jobs(), read_bronze_columns))["name"] is None
