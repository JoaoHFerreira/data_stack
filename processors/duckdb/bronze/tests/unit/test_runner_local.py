"""The whole runner against a local directory, with a DuckDB-only source (no database)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tests.conftest import RunCli, assert_part_names, local_files, read_dataset
from tests.unit.conftest import make_job

pytestmark = pytest.mark.usefixtures("fake_source")

TYPES_SQL = """
SELECT 1::TINYINT AS i8, 2::SMALLINT AS i16, 3::INTEGER AS i32, 4::BIGINT AS i64,
       5::UTINYINT AS u8, 6::UBIGINT AS u64, 1.5::FLOAT AS f32, 2.5::DOUBLE AS f64,
       12345.67::DECIMAL(12,2) AS dec, true AS flag, 'text' AS txt, '\\x01'::BLOB AS bin,
       DATE '2024-01-31' AS d, TIMESTAMP '2024-01-31 12:34:56.123456' AS ts,
       TIMESTAMPTZ '2024-01-31 12:34:56.123456+03' AS tstz,
       TIMESTAMP_NS '2024-01-31 12:34:56.123456789' AS ts_ns,
       TIMESTAMP_MS '2024-01-31 12:34:56.123' AS ts_ms,
       '{"a": 1}'::JSON AS js, 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::UUID AS id,
       TIME '10:11:12' AS tm, INTERVAL 2 HOUR AS iv, [1, 2] AS arr, {'k': 1} AS st,
       170141183460469231731687303715884105727::HUGEINT AS huge, NULL::INTEGER AS empty
"""


def test_type_rule(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(tmp_path / "t", query=TYPES_SQL))
    assert run.code == 0, run.stderr
    table = pq.read_table(tmp_path / "t" / run.result["files"][0])
    expected = {
        "i8": pa.int8(), "i16": pa.int16(), "i32": pa.int32(), "i64": pa.int64(),
        "u8": pa.uint8(), "u64": pa.uint64(), "f32": pa.float32(), "f64": pa.float64(),
        "dec": pa.decimal128(12, 2), "flag": pa.bool_(), "txt": pa.string(), "bin": pa.binary(),
        "d": pa.date32(), "ts": pa.timestamp("us"), "tstz": pa.timestamp("us", tz="UTC"),
        "ts_ns": pa.timestamp("us"), "ts_ms": pa.timestamp("us"),
        "js": pa.string(), "id": pa.string(), "tm": pa.string(), "iv": pa.string(),
        "arr": pa.string(), "st": pa.string(), "huge": pa.string(), "empty": pa.int32(),
        "_ingested_at": pa.timestamp("us", tz="UTC"), "_source": pa.string(),
    }  # fmt: skip
    assert {f.name: f.type for f in table.schema} == expected
    row = table.to_pylist()[0]
    assert row["tstz"] == datetime(2024, 1, 31, 9, 34, 56, 123456, tzinfo=UTC)  # normalised to UTC
    assert row["ts_ns"] == datetime(2024, 1, 31, 12, 34, 56, 123457)  # rounded to microseconds
    assert row["id"] == "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    assert row["huge"] == "170141183460469231731687303715884105727"
    assert row["empty"] is None


def test_metadata_columns(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(tmp_path / "t"))
    table = read_dataset(tmp_path / "t")
    stamps = set(table.column("_ingested_at").to_pylist())
    assert len(stamps) == 1  # one value for the whole run
    stamp = stamps.pop()
    started = datetime.fromisoformat(run.result["started_at"])
    finished = datetime.fromisoformat(run.result["finished_at"])
    assert started <= stamp.replace(microsecond=0) <= finished
    assert set(table.column("_source").to_pylist()) == {"postgres://fake:5432/db/public.numbers"}
    assert table.column_names[-2:] == ["_ingested_at", "_source"]


def test_metadata_columns_can_be_disabled(run_cli: RunCli, tmp_path: Path) -> None:
    run_cli(make_job(tmp_path / "t", add_metadata_columns=False))
    assert read_dataset(tmp_path / "t").column_names == ["id", "name", "bucket"]


def test_query_source_uri(run_cli: RunCli, tmp_path: Path) -> None:
    run_cli(make_job(tmp_path / "t", query="SELECT 1 AS x"))
    assert read_dataset(tmp_path / "t").column("_source").to_pylist() == [
        "postgres://fake:5432/db/query"
    ]


def test_metadata_column_clash_fails(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(tmp_path / "t", query="SELECT 1 AS _source"))
    assert run.code == 1
    assert "add_metadata_columns" in run.stderr
    assert not (tmp_path / "t").exists() or local_files(tmp_path / "t") == []


def test_overwrite_replaces_everything(run_cli: RunCli, tmp_path: Path) -> None:
    target = tmp_path / "t"
    (target / "old_partition=1").mkdir(parents=True)
    (target / "old_partition=1" / "part-00000-old.parquet").write_bytes(b"old")
    (target / "_staging-crashed").mkdir()
    (target / "_staging-crashed" / "x.parquet").write_bytes(b"leftover")
    first = run_cli(make_job(target))
    second = run_cli(make_job(target))
    assert first.code == second.code == 0
    assert local_files(target) == second.result["files"]
    assert sorted(p.name for p in target.iterdir()) == second.result["files"]  # empty dirs pruned
    assert read_dataset(target).num_rows == 10


def test_append_adds_files(run_cli: RunCli, tmp_path: Path) -> None:
    target = tmp_path / "t"
    runs = [run_cli(make_job(target, mode="append")) for _ in range(3)]
    files = [f for run in runs for f in run.result["files"]]
    assert local_files(target) == sorted(files)
    assert len({assert_part_names(run.result["files"]) for run in runs}) == 3  # one uuid per run
    assert read_dataset(target).num_rows == 30


def test_error_if_exists(run_cli: RunCli, tmp_path: Path) -> None:
    target = tmp_path / "t"
    assert run_cli(make_job(target, mode="error_if_exists")).code == 0
    before = local_files(target)
    again = run_cli(make_job(target, mode="error_if_exists"))
    assert again.code == 1
    assert "already holds 1 file" in again.stderr
    assert local_files(target) == before


def test_error_if_exists_accepts_an_empty_directory(run_cli: RunCli, tmp_path: Path) -> None:
    (tmp_path / "t").mkdir()
    assert run_cli(make_job(tmp_path / "t", mode="error_if_exists")).code == 0


def test_failed_overwrite_keeps_the_previous_dataset(run_cli: RunCli, tmp_path: Path) -> None:
    target = tmp_path / "t"
    good = run_cli(make_job(target))
    failing = (
        "SELECT CASE WHEN range = 300000 THEN error('boom') ELSE range END AS id FROM range(400000)"
    )
    bad = run_cli(make_job(target, query=failing))
    assert bad.code == 1
    assert "boom" in bad.stderr
    assert local_files(target) == good.result["files"]  # old files intact, no staging left


def test_partition_by(run_cli: RunCli, tmp_path: Path) -> None:
    query = "SELECT range AS id, IF(range % 4 = 0, NULL, range % 2) AS p FROM range(8)"
    run = run_cli(make_job(tmp_path / "t", query=query, partition_by=["p"]))
    assert run.code == 0, run.stderr
    files = run.result["files"]
    assert {f.split("/")[0] for f in files} == {"p=0", "p=1", "p=__HIVE_DEFAULT_PARTITION__"}
    assert_part_names(files)
    assert "p" not in pq.read_table(tmp_path / "t" / files[0]).column_names  # value is in the path
    assert read_dataset(tmp_path / "t").num_rows == 8


def test_partition_by_can_keep_the_column(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(
        make_job(tmp_path / "t", partition_by=["bucket"], duckdb={"write_partition_columns": True})
    )
    assert "bucket" in pq.read_table(tmp_path / "t" / run.result["files"][0]).column_names


def test_partition_by_unknown_column_fails(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(tmp_path / "t", partition_by=["nope"]))
    assert run.code == 1
    assert "partition_by column(s) ['nope']" in run.stderr


def test_partition_by_metadata_column(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(tmp_path / "t", partition_by=["_source"]))
    assert run.code == 0, run.stderr


def test_empty_result_writes_one_file_with_the_schema(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(tmp_path / "t", query="SELECT 1::INTEGER AS a, 'x' AS b WHERE false"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 0
    assert len(run.result["files"]) == 1
    table = pq.read_table(tmp_path / "t" / run.result["files"][0])
    assert table.num_rows == 0
    assert table.column_names == ["a", "b", "_ingested_at", "_source"]


def test_empty_partitioned_result_writes_nothing(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(
        make_job(tmp_path / "t", query="SELECT 1 AS a, 2 AS p WHERE false", partition_by=["p"])
    )
    assert run.code == 0, run.stderr
    assert (run.result["rows"], run.result["files"]) == (0, [])


def test_empty_overwrite_clears_the_target(run_cli: RunCli, tmp_path: Path) -> None:
    target = tmp_path / "t"
    run_cli(make_job(target))
    run = run_cli(make_job(target, query="SELECT 1 AS a, 2 AS p WHERE false", partition_by=["p"]))
    assert run.code == 0
    assert local_files(target) == []


def test_file_splitting_by_row_groups(run_cli: RunCli, tmp_path: Path) -> None:
    query = "SELECT range AS id FROM range(10000)"
    options = {"row_group_size": 2048, "row_groups_per_file": 1}
    run = run_cli(make_job(tmp_path / "t", query=query, duckdb=options))
    assert run.code == 0, run.stderr
    files = run.result["files"]
    assert len(files) == 5  # ceil(10000 / 2048)
    assert_part_names(files)
    assert [pq.ParquetFile(tmp_path / "t" / f).metadata.num_rows for f in files] == [2048] * 4 + [
        1808
    ]
    assert sorted(read_dataset(tmp_path / "t").column("id").to_pylist()) == list(range(10000))


def test_file_splitting_by_size(run_cli: RunCli, tmp_path: Path) -> None:
    query = "SELECT range AS id, md5(range::VARCHAR) AS h FROM range(200000)"
    run = run_cli(
        make_job(tmp_path / "t", query=query, duckdb={"file_size_bytes": "1MB", "threads": 1})
    )
    assert run.code == 0, run.stderr
    assert len(run.result["files"]) > 1
    assert read_dataset(tmp_path / "t").num_rows == 200000


def test_splitting_with_partitions_numbers_files_across_partitions(
    run_cli: RunCli, tmp_path: Path
) -> None:
    query = "SELECT range AS id, range % 2 AS p FROM range(10000)"
    options = {"row_group_size": 2048, "row_groups_per_file": 1}
    run = run_cli(make_job(tmp_path / "t", query=query, partition_by=["p"], duckdb=options))
    files = run.result["files"]
    assert_part_names(files)  # indexes 0..n-1 over the whole run
    assert len(files) == 6


@pytest.mark.parametrize(
    ("compression", "level", "codec"),
    [
        ("snappy", None, "SNAPPY"),
        ("zstd", 9, "ZSTD"),
        ("gzip", None, "GZIP"),
        ("none", None, "UNCOMPRESSED"),
    ],
)
def test_compression(
    run_cli: RunCli, tmp_path: Path, compression: str, level: int | None, codec: str
) -> None:
    options = {"compression_level": level} if level else None
    run = run_cli(make_job(tmp_path / "t", compression=compression, duckdb=options))
    assert run.code == 0, run.stderr
    meta = pq.ParquetFile(tmp_path / "t" / run.result["files"][0]).metadata
    assert meta.row_group(0).column(0).compression == codec


def test_row_group_size(run_cli: RunCli, tmp_path: Path) -> None:
    query = "SELECT range AS id FROM range(10000)"
    run = run_cli(make_job(tmp_path / "t", query=query, duckdb={"row_group_size": 4096}))
    meta = pq.ParquetFile(tmp_path / "t" / run.result["files"][0]).metadata
    assert [meta.row_group(i).num_rows for i in range(meta.num_row_groups)] == [4096, 4096, 1808]


def test_engine_tuning_options_are_applied(run_cli: RunCli, tmp_path: Path) -> None:
    options = {"memory_limit": "256MB", "threads": 1, "temp_directory": str(tmp_path / "spill"),
               "preserve_insertion_order": False}  # fmt: skip
    query = "SELECT current_setting('memory_limit') AS m, current_setting('threads') AS t"
    run = run_cli(make_job(tmp_path / "t", query=query, duckdb=options))
    assert run.code == 0, run.stderr
    row = read_dataset(tmp_path / "t").to_pylist()[0]
    assert row["t"] == 1
    assert row["m"].endswith("MiB")


def test_file_uri_target(run_cli: RunCli, tmp_path: Path) -> None:
    run = run_cli(make_job(f"file://{tmp_path}/t"))
    assert run.code == 0, run.stderr
    assert run.result["target"] == f"file://{tmp_path}/t"
    assert local_files(tmp_path / "t") == run.result["files"]


def test_target_that_is_a_file_fails(run_cli: RunCli, tmp_path: Path) -> None:
    (tmp_path / "t").write_text("not a directory")
    run = run_cli(make_job(tmp_path / "t"))
    assert run.code == 1
    assert "not a directory" in run.stderr
