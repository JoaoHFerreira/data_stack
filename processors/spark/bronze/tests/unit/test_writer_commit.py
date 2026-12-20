"""The commit step of the writer: final names and the overwrite / append / error_if_exists rules.

These tests drive :func:`spark_bronze.writer.commit` with a small pathlib implementation of
the ``FileSystem`` protocol, so they run on a temporary directory without Spark.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from spark_bronze.errors import JobRuntimeError
from spark_bronze.storage import LakeLocation, parse_location
from spark_bronze.writer import check_target_empty, commit, final_name, is_data_file, plan_moves, staging_name

RUN = "11111111-2222-3333-4444-555555555555"


class LocalFileSystem:
    """The writer's ``FileSystem`` protocol on local disk; can fail the n-th move."""

    def __init__(self, fail_on_move: int | None = None) -> None:
        self.fail_on_move = fail_on_move
        self.moves = 0

    @staticmethod
    def _local(uri: str) -> Path:
        assert uri.startswith("file://"), uri
        return Path(uri[len("file://") :])

    def list_files(self, root: str) -> list[str]:
        base = self._local(root)
        if not base.exists():
            return []
        return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())

    def move(self, source: str, destination: str) -> None:
        self.moves += 1
        if self.fail_on_move == self.moves:
            raise OSError("disk on fire")
        target = self._local(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        self._local(source).rename(target)

    def delete(self, path: str, recursive: bool = False) -> None:
        local = self._local(path)
        if local.is_dir() and recursive:
            for child in sorted(local.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                child.rmdir() if child.is_dir() else child.unlink()
            local.rmdir()
        elif local.exists():
            local.unlink()

    def remove_dir_if_empty(self, path: str) -> None:
        local = self._local(path)
        if local.is_dir() and not any(local.iterdir()):
            local.rmdir()


def touch(root: Path, *relatives: str) -> None:
    for relative in relatives:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


def files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def dirs(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir())


@pytest.fixture
def target(tmp_path: Path) -> tuple[Path, LakeLocation, str]:
    root = tmp_path / "orders"
    location = parse_location(str(root))
    return root, location, location.child(staging_name(RUN))


def stage(root: Path, *spark_files: str) -> None:
    touch(root / staging_name(RUN), "_SUCCESS", *spark_files)


# ------------------------------------------------------------------ naming


def test_final_names_follow_the_spec():
    assert final_name(0, RUN) == f"part-00000-{RUN}.parquet"
    assert final_name(123, RUN) == f"part-00123-{RUN}.parquet"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("part-00000-x-c000.snappy.parquet", True),
        ("country=BR/part-00000-x.parquet", True),
        ("_SUCCESS", False),
        (".part-00000-x.parquet.crc", False),
        ("_metadata.parquet", False),
        ("notes.txt", False),
    ],
)
def test_is_data_file(name, expected):
    assert is_data_file(name) is expected


def test_plan_moves_numbers_files_across_partitions():
    staged = [
        "country=BR/part-00001-abc-c000.snappy.parquet",
        "_SUCCESS",
        "country=AR/part-00000-abc-c000.snappy.parquet",
        "country=BR/part-00000-abc-c000.snappy.parquet",
    ]
    assert plan_moves(staged, RUN) == [
        ("country=AR/part-00000-abc-c000.snappy.parquet", f"country=AR/part-00000-{RUN}.parquet"),
        ("country=BR/part-00000-abc-c000.snappy.parquet", f"country=BR/part-00001-{RUN}.parquet"),
        ("country=BR/part-00001-abc-c000.snappy.parquet", f"country=BR/part-00002-{RUN}.parquet"),
    ]


# -------------------------------------------------------------------- modes


def test_overwrite_replaces_everything_including_old_partitions_and_debris(target):
    root, location, staging = target
    touch(root, "part-00000-old.parquet", "country=CL/part-00000-old.parquet", "_tmp-spark-bronze-dead/x.parquet")
    stage(root, "country=BR/part-00000-a-c000.snappy.parquet", "country=AR/part-00001-a-c000.snappy.parquet")

    new = commit(LocalFileSystem(), location, staging, "overwrite", RUN)

    assert new == [f"country=AR/part-00000-{RUN}.parquet", f"country=BR/part-00001-{RUN}.parquet"]
    # Only the staging directory (removed by write_dataset's cleanup) is left besides the new files.
    assert [f for f in files(root) if not f.startswith(staging_name(RUN))] == new
    assert "country=CL" not in dirs(root)
    assert "_tmp-spark-bronze-dead" not in dirs(root)


def test_overwrite_of_an_empty_result_leaves_only_the_new_empty_file(target):
    root, location, staging = target
    touch(root, "part-00000-old.parquet")
    stage(root, "part-00000-a-c000.snappy.parquet")
    assert commit(LocalFileSystem(), location, staging, "overwrite", RUN) == [f"part-00000-{RUN}.parquet"]
    assert "part-00000-old.parquet" not in files(root)


def test_append_keeps_existing_files(target):
    root, location, staging = target
    touch(root, "part-00000-old.parquet", "country=CL/part-00000-old.parquet")
    stage(root, "country=CL/part-00000-a-c000.snappy.parquet")

    new = commit(LocalFileSystem(), location, staging, "append", RUN)

    assert new == [f"country=CL/part-00000-{RUN}.parquet"]
    remaining = [f for f in files(root) if not f.startswith(staging_name(RUN))]
    assert remaining == sorted(["part-00000-old.parquet", "country=CL/part-00000-old.parquet", *new])


def test_a_failed_move_keeps_the_previous_dataset(target):
    root, location, staging = target
    touch(root, "part-00000-old.parquet")
    stage(root, "part-00000-a-c000.snappy.parquet", "part-00001-a-c000.snappy.parquet")

    with pytest.raises(OSError, match="disk on fire"):
        commit(LocalFileSystem(fail_on_move=2), location, staging, "overwrite", RUN)

    assert [f for f in files(root) if not f.startswith(staging_name(RUN))] == ["part-00000-old.parquet"]


def test_nothing_staged_with_overwrite_empties_the_target(target):
    root, location, staging = target
    touch(root, "a=1/part-00000-old.parquet")
    stage(root)  # partitioned empty result: Spark writes only _SUCCESS
    assert commit(LocalFileSystem(), location, staging, "overwrite", RUN) == []
    assert [f for f in files(root) if not f.startswith(staging_name(RUN))] == []


def test_error_if_exists(target):
    root, location, _ = target
    check_target_empty(LocalFileSystem(), location, str(root))  # missing directory: fine
    root.mkdir()
    check_target_empty(LocalFileSystem(), location, str(root))  # empty directory: fine
    touch(root, "_SUCCESS")
    with pytest.raises(JobRuntimeError, match=r"already holds 1 file\(s\) \(e.g. _SUCCESS\)"):
        check_target_empty(LocalFileSystem(), location, str(root))
