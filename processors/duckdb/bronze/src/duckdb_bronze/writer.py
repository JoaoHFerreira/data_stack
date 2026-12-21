"""Parquet writing with ``COPY ... TO`` and the final file names of the spec."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence

import duckdb

from duckdb_bronze import sql
from duckdb_bronze.config import DuckDBOptions, TargetConfig
from duckdb_bronze.storage.base import Storage

STAGING_PREFIX = "_staging-"  # leading "_": readers ignore it (spec "File names")
_DUCKDB_COMPRESSION = {"snappy": "snappy", "zstd": "zstd", "gzip": "gzip", "none": "uncompressed"}
_PART = re.compile(r"^part-(\d+)\.parquet$")


def staging_dir(run_id: str) -> str:
    return f"{STAGING_PREFIX}{run_id}"


def writes_directory(target: TargetConfig, options: DuckDBOptions) -> bool:
    """COPY writes a directory (many files) when partitioning or splitting, else one file."""
    return bool(target.partition_by) or options.splits_files


def copy_options(target: TargetConfig, options: DuckDBOptions) -> list[str]:
    items = ["FORMAT parquet", f"COMPRESSION {_DUCKDB_COMPRESSION[target.compression]}"]
    if options.compression_level is not None:
        items.append(f"COMPRESSION_LEVEL {options.compression_level}")
    if options.row_group_size is not None:
        items.append(f"ROW_GROUP_SIZE {options.row_group_size}")
    if options.row_groups_per_file is not None:
        items.append(f"ROW_GROUPS_PER_FILE {options.row_groups_per_file}")
    if isinstance(options.file_size_bytes, str):
        items.append(f"FILE_SIZE_BYTES {sql.literal(options.file_size_bytes)}")
    elif options.file_size_bytes is not None:
        items.append(f"FILE_SIZE_BYTES {options.file_size_bytes}")
    if target.partition_by:
        items.append(f"PARTITION_BY ({', '.join(sql.ident(c) for c in target.partition_by)})")
        if options.write_partition_columns:
            items.append("WRITE_PARTITION_COLUMNS true")
    if writes_directory(target, options):
        items.append("FILENAME_PATTERN 'part-{i}'")
    items.append("RETURN_FILES true")
    return items


def copy_statement(select_sql: str, destination: str, target: TargetConfig, options: DuckDBOptions) -> str:
    options_sql = ", ".join(copy_options(target, options))
    return f"COPY ({select_sql}) TO {sql.literal(destination)} ({options_sql})"


class ParquetWriter:
    """Runs ``COPY ... TO`` for one target with the job's DuckDB options."""

    def __init__(
        self,
        con: duckdb.DuckDBPyConnection,
        storage: Storage,
        target: TargetConfig,
        options: DuckDBOptions,
    ) -> None:
        self._con = con
        self._storage = storage
        self._target = target
        self._options = options

    def write(self, select_sql: str, staging: str) -> tuple[int, list[str]]:
        """Run COPY into ``staging``; return (rows, files relative to ``staging``)."""
        destination = self._prepare_destination(staging)
        statement = copy_statement(select_sql, destination, self._target, self._options)
        row = self._con.execute(statement).fetchone()
        if row is None:  # pragma: no cover - COPY always returns one row
            raise RuntimeError("COPY returned no result")
        rows, files = int(row[0]), list(row[1])
        root = staging + "/"
        staged = [self._storage.relative(str(f)) for f in files]
        return rows, [path.removeprefix(root) for path in staged]

    def _prepare_destination(self, staging: str) -> str:
        if writes_directory(self._target, self._options):
            self._storage.prepare_dir("")  # DuckDB creates the staging directory, not its parents
            return self._storage.uri(staging)
        self._storage.prepare_dir(staging)
        return self._storage.uri(f"{staging}/part-0.parquet")


def final_names(staged: Sequence[str], run_id: str) -> list[tuple[str, str]]:
    """``(staged, final)`` pairs: ``<partition dirs>/part-<5-digit index>-<run id>.parquet``.

    The index runs over all files of the run (across partitions), in a stable order.
    """

    def order(path: str) -> tuple[str, int, str]:
        directory, name = posixpath.split(path)
        match = _PART.match(name)
        return (directory, int(match.group(1)) if match else 1 << 62, name)

    moves = []
    for index, path in enumerate(sorted(staged, key=order)):
        directory = posixpath.dirname(path)
        name = f"part-{index:05d}-{run_id}.parquet"
        moves.append((path, posixpath.join(directory, name) if directory else name))
    return moves
