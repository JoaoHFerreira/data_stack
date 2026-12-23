import pyarrow as pa
import pytest

from pipeline_e2e.columns import DEFINITIONS, compare_columns, written_columns
from pipeline_e2e.datasets import DATASETS
from pipeline_e2e.gold_check import GOLD_TABLES
from pipeline_e2e.pipeline import written_tables

DELIVERY = pa.schema(
    {
        "month": pa.date32(),
        "warehouse_id": pa.int64(),
        "carrier": pa.string(),
        "warehouse_code": pa.string(),
        "warehouse_name": pa.string(),
        "shipments": pa.int64(),
        "delivered": pa.int64(),
        "on_time": pa.int64(),
        "late": pa.int64(),
        "days_to_deliver_avg": pa.float64(),
        "days_to_deliver_p95": pa.float64(),
        "_gold_processed_at": pa.timestamp("us", tz="UTC"),
    }
)


class OneTableLake:
    """Holds delivery_performance only."""

    def __init__(self, schema):
        self._schema = schema

    def columns(self, layer, name):
        if name != "delivery_performance":
            raise FileNotFoundError(name)
        return written_columns(self._schema, layer)


def problem_of(schema):
    results = {
        name: problem for name, _, problem in compare_columns(OneTableLake(schema), "gold", defined("gold"))
    }
    assert "no dataset" in results["daily_sales"]
    return results["delivery_performance"]


def test_the_checked_tables_are_those_of_the_pipeline_and_each_is_defined():
    assert written_tables("gold") == {table.name for table in GOLD_TABLES}
    assert written_tables("silver") == written_tables("bronze") == {dataset.name for dataset in DATASETS}
    for layer in ("silver", "gold"):
        assert written_tables(layer) <= defined(layer)


def defined(layer):
    return {path.stem for path in (DEFINITIONS / layer / "commerce").glob("*.yaml")}


def test_silver_may_keep_a_smaller_integer_than_its_definition_and_gold_may_not():
    schema = pa.schema({"boxes": pa.uint8(), "capacity": pa.uint32()})
    assert written_columns(schema, "silver") == [("boxes", "integer"), ("capacity", "bigint")]
    assert written_columns(schema, "gold") == [("boxes", "uint8"), ("capacity", "uint32")]


def test_the_same_columns_are_no_problem():
    assert problem_of(DELIVERY) is None


@pytest.mark.parametrize(
    ("schema", "problem"),
    [
        (
            DELIVERY.set(5, pa.field("shipments", pa.float64())),
            "column 6: defined as shipments bigint, the file has shipments double",
        ),
        (
            DELIVERY.remove(11),
            "column 12: defined as _gold_processed_at timestamp, the file has nothing",
        ),
        (
            DELIVERY.append(pa.field("extra", pa.decimal128(9, 1))),
            "column 13: defined as nothing, the file has extra decimal(9,1)",
        ),
        (
            DELIVERY.set(2, pa.field("company", pa.string())),
            "column 3: defined as carrier varchar, the file has company varchar",
        ),
    ],
)
def test_a_difference_is_reported(schema, problem):
    assert problem_of(schema) == problem
