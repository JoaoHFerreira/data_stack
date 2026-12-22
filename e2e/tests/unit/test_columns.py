import pyarrow as pa
import pytest

from pipeline_e2e.columns import DEFINITIONS, compare_columns, written_columns
from pipeline_e2e.gold_check import GOLD_TABLES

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

    def gold_columns(self, name):
        if name != "delivery_performance":
            raise FileNotFoundError(name)
        return written_columns(self._schema)


def problem_of(schema):
    results = {name: problem for name, _, problem in compare_columns(OneTableLake(schema))}
    assert "no dataset" in results["daily_sales"]
    return results["delivery_performance"]


def test_the_checked_tables_are_the_defined_ones():
    assert {path.stem for path in DEFINITIONS.glob("*.yaml")} == {table.name for table in GOLD_TABLES}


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
