"""Write a DataFrame as the bronze dataset: staging, final names and the three modes.

Spark names its own output files (``part-00000-<job uuid>-c000.snappy.parquet``), so a
run always goes through a staging prefix inside the target::

    <target>/_tmp-spark-bronze-<run id>/...     Spark writes here (hidden from readers)
    <target>/[col=value/]part-00000-<run id>.parquet

Then :func:`commit` moves the staged files to their final names. For ``overwrite`` the
old files are deleted only after every new file is in place, and if a move fails the
moved files are removed again, so a failed run leaves the previous dataset as it was.
The staging prefix starts with ``_``, which Spark, Arrow, DuckDB and friends skip.
"""

from __future__ import annotations

import logging
import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from spark_bronze.errors import JobRuntimeError
from spark_bronze.storage import FileSystem, LakeLocation, join, parent

if TYPE_CHECKING:
    from pyspark.sql import DataFrame

log = logging.getLogger(__name__)

STAGING_PREFIX = "_tmp-spark-bronze-"


@dataclass(frozen=True)
class WriteSettings:
    mode: str
    compression: str
    partition_by: tuple[str, ...] = ()
    max_records_per_file: int | None = None


def staging_name(run_id: str) -> str:
    return f"{STAGING_PREFIX}{run_id}"


def final_name(index: int, run_id: str) -> str:
    return f"part-{index:05d}-{run_id}.parquet"


def is_data_file(relative: str) -> bool:
    """A Parquet data file, not a marker such as ``_SUCCESS`` or a hidden ``.crc`` file."""
    name = posixpath.basename(relative)
    return name.endswith(".parquet") and not name.startswith(("_", "."))


def plan_moves(staged: Iterable[str], run_id: str) -> list[tuple[str, str]]:
    """Pair each staged data file with its final path, both relative.

    Files are numbered in sorted order over the whole run; a file stays in its hive
    partition directory (``country=BR/``).
    """
    data_files = sorted(path for path in staged if is_data_file(path))
    return [
        (path, posixpath.join(parent(path), final_name(index, run_id)))
        for index, path in enumerate(data_files)
    ]


def check_target_empty(fs: FileSystem, location: LakeLocation, path: str) -> None:
    """``error_if_exists``: fail if the target already holds any file."""
    existing = fs.list_files(location.uri)
    if existing:
        raise JobRuntimeError(
            f"target {path} already holds {len(existing)} file(s) (e.g. {existing[0]}) "
            "and mode is error_if_exists"
        )


def write_dataset(
    df: DataFrame, fs: FileSystem, location: LakeLocation, settings: WriteSettings, run_id: str
) -> list[str]:
    """Write ``df`` under ``location`` following ``settings.mode``; return the new files (relative)."""
    staging = location.child(staging_name(run_id))
    try:
        log.info("writing to staging %s", staging)
        writer = df.write.mode("errorifexists").option("compression", settings.compression)
        if settings.max_records_per_file:
            writer = writer.option("maxRecordsPerFile", settings.max_records_per_file)
        if settings.partition_by:
            writer = writer.partitionBy(*settings.partition_by)
        writer.parquet(staging)
        return commit(fs, location, staging, settings.mode, run_id)
    finally:
        _cleanup(fs, staging)


def commit(fs: FileSystem, location: LakeLocation, staging: str, mode: str, run_id: str) -> list[str]:
    """Move the staged files into the dataset, applying ``mode``; return the new files."""
    moves = plan_moves(fs.list_files(staging), run_id)
    own_staging = posixpath.basename(staging.rstrip("/"))
    old_files = (
        [path for path in fs.list_files(location.uri) if path.split("/", 1)[0] != own_staging]
        if mode == "overwrite"
        else []
    )
    _move_all(fs, location, staging, moves)
    if old_files:
        log.info("overwrite: removing %d file(s) of the previous dataset", len(old_files))
        for path in old_files:
            fs.delete(location.child(path))
        _remove_empty_dirs(fs, location, old_files)
    return [destination for _, destination in moves]


def _move_all(fs: FileSystem, location: LakeLocation, staging: str, moves: Sequence[tuple[str, str]]) -> None:
    moved: list[str] = []
    try:
        for source, destination in moves:
            fs.move(join(staging, source), location.child(destination))
            moved.append(destination)
    except Exception:
        _roll_back(fs, location, moved)
        raise


def _roll_back(fs: FileSystem, location: LakeLocation, moved: Sequence[str]) -> None:
    log.error("moving the new files failed; removing the %d already moved", len(moved))
    for destination in moved:
        _best_effort(fs.delete, location.child(destination))


def _remove_empty_dirs(fs: FileSystem, location: LakeLocation, old_files: Iterable[str]) -> None:
    """Remove directories (old hive partitions) that the overwrite left empty, deepest first."""
    directories: set[str] = set()
    for path in old_files:
        directory = parent(path)
        while directory:
            directories.add(directory)
            directory = parent(directory)
    for directory in sorted(directories, key=lambda d: d.count("/"), reverse=True):
        _best_effort(fs.remove_dir_if_empty, location.child(directory))


def _cleanup(fs: FileSystem, staging: str) -> None:
    _best_effort(fs.delete, staging, True)


def _best_effort(operation, *args) -> None:  # type: ignore[no-untyped-def]
    try:
        operation(*args)
    except Exception as exc:  # noqa: BLE001 - cleanup must never hide the original error
        log.warning("cleanup step %s%s failed: %s", getattr(operation, "__name__", operation), args, exc)
