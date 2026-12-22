"""What rows need besides an engine: copies with a mark, comparison with the lake, clear refusals."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from stack_lineage.cli import main
from stack_lineage.errors import LineageError
from stack_lineage.evidence import StoredTable, typed_key
from stack_lineage.lake import LakeDataset, utc_text
from stack_lineage.replay import BronzeRows, Replay, ReplayedRows, RowId, SilverEngine
from stack_lineage.rows import Judge
from stack_lineage.specs import SilverJob, lake_dataset, parse_job

NAN = float("nan")


def dataset(folder: Path, **files: pa.Table) -> LakeDataset:
    for name, table in files.items():
        path = folder / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(table, path.with_suffix(".parquet"))
    return LakeDataset(lake_dataset(str(folder)))


def test_the_copy_marks_every_row_and_changes_nothing_else(tmp_path: Path) -> None:
    first = pa.table({"id": [1, 2], "_source": ["db", None]})
    second = pa.table({"id": [3], "extra": ["x"], "_source": ["db"]})
    bronze = BronzeRows(dataset(tmp_path / "bronze", a=first, b=second))
    assert bronze.names == ("id", "_source", "extra")
    bronze.write_marked(tmp_path / "all")
    copied = ReplayedRows(LakeDataset(lake_dataset(str(tmp_path / "all"))))
    assert copied.ids == [RowId(0, 0), RowId(0, 1), RowId(1, 0)]
    assert copied.table.to_pylist() == [
        {"id": 1, "_source": "db", "extra": None},
        {"id": 2, "_source": None, "extra": None},
        {"id": 3, "_source": "db", "extra": "x"},
    ]
    bronze.write_marked(tmp_path / "one", [RowId(1, 0)])
    assert ReplayedRows(LakeDataset(lake_dataset(str(tmp_path / "one")))).ids == [RowId(1, 0)]


def test_a_column_with_two_types_is_refused(tmp_path: Path) -> None:
    """The engines refuse the dataset as well, so no silver row comes from it."""
    files = dataset(tmp_path, a=pa.table({"id": [1]}), b=pa.table({"id": ["1"]}))
    with pytest.raises(LineageError, match="id has two types"):
        BronzeRows(files)


STORED = pa.table({"id": [1, 1, 2, 3], "score": [0.5, 0.5, NAN, None]})


@pytest.mark.parametrize(
    ("rows", "same"),
    [
        ({"id": [3, 1, 2, 1], "score": [None, 0.5, NAN, 0.5]}, True),
        ({"id": [1, 1, 2, 3], "score": [0.5, 0.5, NAN, 0.0]}, False),
        ({"id": [1, 2, 2, 3], "score": [0.5, NAN, NAN, None]}, False),
        ({"id": [1, 1, 2], "score": [0.5, 0.5, NAN]}, False),
    ],
)
def test_tables_are_equal_whatever_the_order_but_not_whatever_the_count(
    tmp_path: Path, rows: dict[str, Any], same: bool
) -> None:
    assert StoredTable(dataset(tmp_path, a=STORED)).has_exactly(pa.table(rows)) is same


def test_rows_like_treats_null_and_nan_as_values(tmp_path: Path) -> None:
    table = StoredTable(dataset(tmp_path, a=STORED))
    found = [[row.number for row in table.rows_like(STORED.slice(i, 1))] for i in range(4)]
    assert found == [[0, 1], [0, 1], [2], [3]]


def test_partition_columns_are_compared_as_the_text_of_the_folder(tmp_path: Path) -> None:
    files = {"day=2026-12-01__a": pa.table({"id": [1]}), "day=__HIVE__b": pa.table({"id": [2]})}
    renamed = {name.replace("__HIVE", "HIVE"): table for name, table in files.items()}
    table = StoredTable(dataset(tmp_path, **renamed))
    row = pa.table({"id": [1], "day": [dt.date(2026, 12, 1)]})
    (found,) = table.rows_like(row)
    assert found.file.path == "day=2026-12-01/a.parquet"
    assert table.rows_like(pa.table({"id": [1], "day": [dt.date(2026, 12, 2)]})) == []


def test_other_or_nested_columns_are_not_compared(tmp_path: Path) -> None:
    table = StoredTable(dataset(tmp_path / "flat", a=pa.table({"id": [1]})))
    with pytest.raises(LineageError, match="has other columns than the job gives"):
        table.has_exactly(pa.table({"other": [1]}))
    nested = pa.table({"tags": [["a"]]})
    with pytest.raises(LineageError, match="nested columns"):
        StoredTable(dataset(tmp_path / "nested", a=nested)).has_exactly(nested)


def test_a_key_takes_the_type_of_its_column() -> None:
    table = pa.table({"id": [7], "day": [dt.date(2026, 1, 2)], "code": ["007"]})
    typed = typed_key(table, {"id": "007", "day": "2026-01-02", "code": "007"})
    assert {name: value.as_py() for name, value in typed.items()} == table.to_pylist()[0]
    with pytest.raises(LineageError, match="'x' is not a value of id"):
        typed_key(table, {"id": "x"})


def test_a_time_without_zone_is_utc() -> None:
    brasilia = dt.timezone(dt.timedelta(hours=-3))
    assert utc_text(dt.datetime(2026, 1, 1, 0, 0, 0, 5)) == "2026-01-01T00:00:00.000005Z"
    assert utc_text(dt.datetime(2026, 1, 1, tzinfo=brasilia)) == "2026-01-01T03:00:00.000000Z"


def silver_job(**blocks: Any) -> SilverJob:
    raw = {"version": 1, "source": {"path": "/lake/b"}, "target": {"path": "/lake/s"}, **blocks}
    job = parse_job(raw)
    assert isinstance(job, SilverJob)
    return job


def replay_of(job: SilverJob, folder: Path) -> Replay:
    bronze = BronzeRows(dataset(folder / "bronze", a=pa.table({"id": [1]})))
    return Replay(job, SilverEngine("duckdb", ("false",)), bronze, folder / "replay")


@pytest.mark.parametrize(
    "blocks",
    [
        {"source": {"path": "/lake/b", "where": "_source = 'a'"}},
        {"deduplicate": {"keys": ["id"], "order_by": ["_source"]}},
        {"audit": {"record_hash": True, "record_hash_columns": ["id", "_source"]}},
    ],
)
def test_a_job_that_the_mark_would_change_is_refused(tmp_path: Path, blocks: dict[str, Any]) -> None:
    with pytest.raises(LineageError, match="the job uses `_source`"):
        replay_of(silver_job(**blocks), tmp_path)


def test_a_column_that_only_looks_like_source_is_fine(tmp_path: Path) -> None:
    assert replay_of(silver_job(transform={"filters": ["data_source = 'a'"]}), tmp_path)


def test_rule_names_that_cannot_be_told_apart_are_refused(tmp_path: Path) -> None:
    rule = {"type": "expression", "name": "a; b", "expression": "id > 0", "action": "warn"}
    job = silver_job(quality={"rules": [rule]})
    with pytest.raises(LineageError, match="cannot be told apart"):
        Judge(job, replay_of(job, tmp_path))


def test_an_engine_without_a_result_line_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPARK_SILVER_CMD", "echo no result:")
    engine = SilverEngine.find("spark")
    with pytest.raises(LineageError, match="spark-silver gave no result line"):
        engine.run({})
    monkeypatch.setenv("SPARK_SILVER_CMD", "/nowhere/spark-silver")
    with pytest.raises(LineageError, match="set SPARK_SILVER_CMD to its command"):
        SilverEngine.find("spark")


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        (["silver.b.s", "id=1"], "say on which --engine"),
        (["silver.b.s", "id"], "the key needs NAME=VALUE, not 'id'"),
        (["silver.other", "id=1"], "is not a dataset of these jobs"),
        (["sales.orders", "id=1", "--job", "{bronze}"], "give the silver job"),
    ],
)
def test_a_question_that_cannot_be_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], problem: str
) -> None:
    source = {"type": "postgres", "host": "h", "database": "d", "user": "u", "table": "sales.orders"}
    jobs = {
        "bronze": {"version": 1, "source": source, "target": {"path": str(tmp_path / "unread")}},
        "silver": {
            "version": 1,
            "source": {"path": str(tmp_path / "bronze/b")},
            "target": {"path": str(tmp_path / "silver/b/s")},
        },
    }
    for name, job in jobs.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(job))
    given = [argument.format(bronze=tmp_path / "bronze.json") for argument in arguments]
    assert main(["row", *given, "--job", str(tmp_path / "silver.json")]) == 1
    assert problem in capsys.readouterr().err
