"""COPY options and final file names."""

from __future__ import annotations

from pathlib import Path

from duckdb_bronze.config import DuckDBOptions, LocalLocation, TargetConfig
from duckdb_bronze.writer import copy_options, final_names, staging_dir, writes_directory

TARGET = TargetConfig(path="/lake/t", location=LocalLocation(Path("/lake/t")))
RUN = "11111111-2222-3333-4444-555555555555"


def test_single_file_options() -> None:
    assert copy_options(TARGET, DuckDBOptions()) == [
        "FORMAT parquet",
        "COMPRESSION snappy",
        "RETURN_FILES true",
    ]
    assert not writes_directory(TARGET, DuckDBOptions())


def test_all_options() -> None:
    target = TargetConfig(
        path="/lake/t",
        location=LocalLocation(Path("/lake/t")),
        compression="zstd",
        partition_by=("a", "b c"),
    )
    options = DuckDBOptions(
        compression_level=5,
        row_group_size=4096,
        row_groups_per_file=2,
        file_size_bytes="64MB",
        write_partition_columns=True,
    )
    assert copy_options(target, options) == [
        "FORMAT parquet",
        "COMPRESSION zstd",
        "COMPRESSION_LEVEL 5",
        "ROW_GROUP_SIZE 4096",
        "ROW_GROUPS_PER_FILE 2",
        "FILE_SIZE_BYTES '64MB'",
        'PARTITION_BY ("a", "b c")',
        "WRITE_PARTITION_COLUMNS true",
        "FILENAME_PATTERN 'part-{i}'",
        "RETURN_FILES true",
    ]


def test_none_compression_is_uncompressed() -> None:
    target = TargetConfig(path="/x", location=LocalLocation(Path("/x")), compression="none")
    assert "COMPRESSION uncompressed" in copy_options(target, DuckDBOptions(file_size_bytes=1000))


def test_final_names_are_numbered_in_a_stable_order() -> None:
    staged = [
        "p=b/part-0.parquet",
        "p=a/part-10.parquet",
        "p=a/part-2.parquet",
        "p=a/part-0.parquet",
    ]
    assert final_names(staged, RUN) == [
        ("p=a/part-0.parquet", f"p=a/part-00000-{RUN}.parquet"),
        ("p=a/part-2.parquet", f"p=a/part-00001-{RUN}.parquet"),
        ("p=a/part-10.parquet", f"p=a/part-00002-{RUN}.parquet"),
        ("p=b/part-0.parquet", f"p=b/part-00003-{RUN}.parquet"),
    ]


def test_final_names_single_file() -> None:
    assert final_names(["part-0.parquet"], RUN) == [("part-0.parquet", f"part-00000-{RUN}.parquet")]


def test_staging_dir_is_hidden_from_readers() -> None:
    assert staging_dir(RUN).startswith("_")
