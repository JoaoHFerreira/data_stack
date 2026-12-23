from __future__ import annotations

import datetime as dt
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from stack_lineage.lake import LakeDataset, LakeFile, type_name
from stack_lineage.model import Column
from stack_lineage.specs import lake_dataset


def write(path: Path, **columns: pa.Array) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path)


def test_columns_follow_the_order_of_the_silver_spec(tmp_path: Path) -> None:
    write(tmp_path / "day=a%2Fb/part-0.parquet", b=pa.array([1]), a=pa.array(["x"]))
    write(tmp_path / "day=c/part-1.parquet", z=pa.array([1.5]), a=pa.array(["y"]), c=pa.array([True]))
    write(tmp_path / "_staging/part-2.parquet", hidden=pa.array([1]))
    (tmp_path / "_SUCCESS").touch()
    dataset = LakeDataset(lake_dataset(str(tmp_path)))
    assert dataset.columns() == (
        Column("b", "bigint"),
        Column("a", "string"),
        Column("c", "boolean"),
        Column("z", "double"),
        Column("day", "string"),
    )
    assert [table.to_pylist() for _, table in dataset.tables()] == [
        [{"b": 1, "a": "x", "day": "a/b"}],
        [{"z": 1.5, "a": "y", "c": True, "day": "c"}],
    ]


def test_a_dataset_without_files_has_no_columns(tmp_path: Path) -> None:
    assert LakeDataset(lake_dataset(str(tmp_path / "missing"))).columns() is None


def test_the_default_partition_is_null() -> None:
    assert LakeFile("k=__HIVE_DEFAULT_PARTITION__/part-0.parquet").partitions == {"k": None}


@pytest.mark.parametrize(
    ("arrow_type", "name"),
    [
        (pa.decimal128(12, 2), "decimal(12,2)"),
        (pa.large_string(), "string"),
        (pa.timestamp("ns"), "timestamp"),
        (pa.int8(), "tinyint"),
        (pa.uint32(), "uint"),
        (pa.float32(), "float"),
        (pa.binary(4), "binary"),
        (pa.list_(pa.int32()), "other"),
    ],
)
def test_type_names(arrow_type: pa.DataType, name: str) -> None:
    assert type_name(arrow_type) == name


NOON = dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)
LATER = NOON + dt.timedelta(microseconds=1)


def times(*values: dt.datetime | None) -> pa.Array:
    return pa.array(values, pa.timestamp("us", "UTC"))


@pytest.mark.parametrize(
    ("files", "loaded"),
    [
        ([times(NOON, NOON), times(NOON)], NOON),
        ([times(NOON.replace(tzinfo=None)), times()], NOON),  # a file without rows says nothing
        ([times()], None),
        ([times(NOON, LATER)], None),
        ([times(NOON), times(LATER)], None),
        ([times(NOON, None)], None),
        ([times(None)], None),
        ([times(NOON), None], None),
        ([pa.array([1])], None),
    ],
)
def test_the_one_time_at_which_all_rows_were_loaded(
    tmp_path: Path, files: list[pa.Array | None], loaded: dt.datetime | None
) -> None:
    for number, values in enumerate(files):
        columns = {"id": pa.array([1])} if values is None else {"_ingested_at": values}
        write(tmp_path / f"part-{number}.parquet", **columns)
    assert LakeDataset(lake_dataset(str(tmp_path))).loaded_at() == loaded


def test_files_without_statistics_do_not_say_when_they_were_loaded(tmp_path: Path) -> None:
    pq.write_table(pa.table({"_ingested_at": times(NOON)}), tmp_path / "p.parquet", write_statistics=False)
    assert LakeDataset(lake_dataset(str(tmp_path))).loaded_at() is None
    nanoseconds = pa.table({"_ingested_at": pa.array([1], pa.timestamp("ns"))})
    pq.write_table(nanoseconds, tmp_path / "p.parquet")
    assert LakeDataset(lake_dataset(str(tmp_path))).loaded_at() is None
