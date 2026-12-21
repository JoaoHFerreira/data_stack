"""File layout, commit rules and dataset listing rules (no JVM)."""

import pytest

from silver_spark.errors import JobRuntimeError
from silver_spark.spec import Location
from silver_spark.storage import data_files, hadoop_uri, is_hidden
from silver_spark.writer import (
    WriteResult,
    check_error_if_exists,
    commit,
    doomed_files,
    final_names,
    staging_dir,
)

RUN = "11111111-2222-3333-4444-555555555555"


def test_final_names_keep_partition_dirs_and_number_globally():
    staged = [
        "part-00001-x-c000.snappy.parquet",
        "_SUCCESS",
        "d=2026-01-02/part-00000-x-c000.snappy.parquet",
        "d=2026-01-01/part-00003-x-c000.snappy.parquet",
        "d=2026-01-01/.part-00003.crc",
    ]
    assert final_names(staged, RUN) == [
        ("d=2026-01-01/part-00003-x-c000.snappy.parquet", f"d=2026-01-01/part-00000-{RUN}.parquet"),
        ("d=2026-01-02/part-00000-x-c000.snappy.parquet", f"d=2026-01-02/part-00001-{RUN}.parquet"),
        ("part-00001-x-c000.snappy.parquet", f"part-00002-{RUN}.parquet"),
    ]
    assert staging_dir(RUN) == f"_silver_tmp_{RUN}"


def test_doomed_files_per_mode():
    old = ["a.parquet", "p=1/b.parquet", "p=2/c.parquet"]
    written = WriteResult(files=["p=1/new.parquet"], directories={"p=1"})
    assert doomed_files("overwrite", old, written) == old
    assert doomed_files("merge", old, written) == old
    assert doomed_files("overwrite_partitions", old, written) == ["p=1/b.parquet"]
    assert doomed_files("append", old, written) == []


class FakeLake:
    def __init__(self, files):
        self.files = list(files)
        self.location = Location("/x", "file", "/x")
        self.deleted = []

    def exists(self):
        return bool(self.files)

    def list_files(self):
        return self.files

    def list_data_files(self):
        return data_files(self.files, "/x")

    def delete(self, relatives):
        self.deleted += list(relatives)
        return len(relatives)


def test_commit_and_error_if_exists():
    lake = FakeLake(["a.parquet"])
    assert commit(lake, "overwrite", ["a.parquet"], WriteResult(files=["b.parquet"])) == 1
    assert lake.deleted == ["a.parquet"]
    with pytest.raises(JobRuntimeError, match="already holds files"):
        check_error_if_exists(lake)
    check_error_if_exists(FakeLake([]))


def test_data_files_rules():
    files = data_files(
        [
            "d=1/a.parquet",
            "d=1/_tmp.parquet",
            "d=__HIVE_DEFAULT_PARTITION__/b.parquet",
            "d=1/notes.txt",
            "_x/c.parquet",
        ],
        "/x",
    )
    assert [(f.relative, f.partitions) for f in files] == [
        ("d=1/a.parquet", (("d", "1"),)),
        ("d=__HIVE_DEFAULT_PARTITION__/b.parquet", (("d", None),)),
    ]
    with pytest.raises(JobRuntimeError, match="inconsistent"):
        data_files(["d=1/a.parquet", "b.parquet"], "/x")
    with pytest.raises(JobRuntimeError, match="not a col=value"):
        data_files(["junk/a.parquet"], "/x")


def test_paths():
    assert hadoop_uri(Location("s3://b/k/", "s3", "b/k")) == "s3a://b/k"
    assert hadoop_uri(Location("/lake/a", "file", "/lake/a")) == "file:///lake/a"
    assert (
        is_hidden("_silver_tmp_x/a.parquet")
        and is_hidden("d=1/.a.parquet")
        and not is_hidden("d=1/a.parquet")
    )
