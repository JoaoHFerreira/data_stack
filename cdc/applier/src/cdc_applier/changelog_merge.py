"""Merges the small files of the change log, one closed day at a time (CDC_SPEC.md, section 6).

The log is plain Parquet: no transaction says which files count. Two rules keep every event, also when a
run stops half-way, when a reader is in the middle, or when two runs meet:

1. a merged file is never changed or deleted, and every one gets a new name;
2. a small file is deleted only after its rows were read back from a merged file.

So an event can be there twice for a while, and is never missing. The name of a merged file sorts after
those of the small ones: S3 lists by name, so a listing that no longer has a small file has the merged one.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import uuid
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import groupby
from typing import Any

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq

from cdc_applier.config import S3Config
from cdc_applier.storage import arrow_filesystem, file_remover

log = logging.getLogger(__name__)

SMALL_FILE = re.compile(r"part-00000-[0-9a-f-]{36}\.parquet")
MERGED_FILE = re.compile(r"part-merged-[0-9a-f-]{36}\.parquet")
DAY_FOLDER = re.compile(r"_ingest_date=(\d{4}-\d{2}-\d{2})")
ROW_GROUP_BYTES = 64 * 1024 * 1024  # in memory; what is held at a time while reading, writing and comparing
PARALLEL_FILES = 32
PARALLEL_FILE_BYTES = 2 * 1024 * 1024  # compressed: the JSON of the events is many times larger in memory

Batch = tuple[str, int]  # topic and `_ingested_at`: what all rows of a small file share


class ChangeLogMergeError(RuntimeError):
    """A merged file does not hold what it should; no small file was deleted for it."""


@dataclass
class MergeResult:
    days: list[str] = field(default_factory=list)
    files_added: int = 0
    files_removed: int = 0
    rows: int = 0  # in the files added


@dataclass
class RowGroup:
    """The rows of some small files, one after the other."""

    table: pa.Table
    files: list[tuple[Batch, pafs.FileInfo]]


class ChangeLogMerger:
    def __init__(self, path: str, s3: S3Config, target_file_bytes: int):
        self.fs, self.root = arrow_filesystem(path, s3)
        self.remove = file_remover(path, s3)
        self.target_file_bytes = target_file_bytes
        self.result = MergeResult()

    def run(self, today: dt.date) -> dict[str, Any]:
        """Merge every day before ``today`` (UTC): the applier still writes in the folder of today."""
        for folder, day in self._days():
            if day < today.isoformat() and self._merge_day(folder):
                self.result.days.append(day)
        return dict(self.result.__dict__)

    def _days(self) -> list[tuple[str, str]]:
        found = self.fs.get_file_info(pafs.FileSelector(self.root, allow_not_found=True))
        folders = [(info.path, DAY_FOLDER.fullmatch(info.base_name)) for info in found]
        return sorted((path, match.group(1)) for path, match in folders if match)

    def _merge_day(self, folder: str) -> bool:
        found = [info for info in self.fs.get_file_info(pafs.FileSelector(folder)) if info.is_file]
        small = sorted(
            (info for info in found if SMALL_FILE.fullmatch(info.base_name)),
            key=lambda info: (info.mtime_ns, info.path),
        )
        merged = [info for info in found if MERGED_FILE.fullmatch(info.base_name)]
        if not small or len(small + merged) == 1:
            return False
        before = self.result.files_removed + self.result.files_added
        if merged:
            small = self._without_merged(small, merged)
        for path, files in self._write(folder, small):
            self._delete_merged(path, files)
        removed, added = self.result.files_removed, self.result.files_added
        log.info("change log %s: done; %d small files in %d merged ones so far", folder, removed, added)
        return removed + added > before

    def _without_merged(
        self, small: list[pafs.FileInfo], merged: Iterable[pafs.FileInfo]
    ) -> list[pafs.FileInfo]:
        """Finish an earlier run that stopped between writing a merged file and deleting the small ones."""
        files = [
            (batch, info)
            for info, table in self._read(small, columns=["_topic", "_ingested_at"])
            if (batch := _only_batch(table)) is not None
        ]
        gone: set[str] = set()
        for file in merged:
            held = self._held(file.path, [entry for entry in files if entry[1].path not in gone])
            self._delete(held)
            gone.update(info.path for info in held)
        return [info for info in small if info.path not in gone]

    def _delete_merged(self, path: str, files: list[tuple[Batch, pafs.FileInfo]]) -> None:
        held = self._held(path, files)
        if len(held) != len(files):
            raise ChangeLogMergeError(
                f"{path} holds the rows of {len(held)} of its {len(files)} small files: none was deleted"
            )
        self._delete(held)

    def _delete(self, files: Sequence[pafs.FileInfo]) -> None:
        with ThreadPoolExecutor(PARALLEL_FILES) as pool:
            list(pool.map(self.remove, [info.path.removeprefix(f"{self.root}/") for info in files]))
        self.result.files_removed += len(files)

    # ---------------------------------------------------------------- write

    def _write(
        self, folder: str, small: Sequence[pafs.FileInfo]
    ) -> Iterator[tuple[str, list[tuple[Batch, pafs.FileInfo]]]]:
        """Write merged files of about the target size; yields each with the small files that are in it."""
        groups = self._row_groups(small)
        group = next(groups, None)
        while group is not None:
            schema, files, content = group.table.schema, [], pa.BufferOutputStream()
            with pq.ParquetWriter(content, schema, compression="zstd") as writer:
                while True:
                    writer.write_table(group.table, row_group_size=group.table.num_rows)
                    files += group.files
                    self.result.rows += group.table.num_rows
                    group = next(groups, None)
                    full = content.tell() >= self.target_file_bytes
                    if full or group is None or group.table.schema != schema:
                        break
            path = f"{folder}/part-merged-{uuid.uuid4()}.parquet"
            self._store(path, content.getvalue())
            self.result.files_added += 1
            yield path, files

    def _store(self, path: str, content: pa.Buffer) -> None:
        """All or nothing: S3 shows an object when it is complete, a disk after the rename."""
        local = isinstance(self.fs, pafs.LocalFileSystem)
        written = f"{path}.tmp" if local else path
        with self.fs.open_output_stream(written) as stream:
            stream.write(content)
        if local:
            self.fs.move(written, path)

    def _row_groups(self, small: Sequence[pafs.FileInfo]) -> Iterator[RowGroup]:
        tables: list[pa.Table] = []
        files: list[tuple[Batch, pafs.FileInfo]] = []
        size = 0
        for info, table in self._read(small):
            batch = _only_batch(table)
            if batch is None:
                log.warning("change log: %s is not one batch of the applier, it is left alone", info.path)
                continue
            full = size + table.nbytes > ROW_GROUP_BYTES
            if tables and (full or table.schema != tables[0].schema):
                yield RowGroup(pa.concat_tables(tables), files)
                tables, files, size = [], [], 0
            size += table.nbytes
            tables.append(table)
            files.append((batch, info))
        if tables:
            yield RowGroup(pa.concat_tables(tables), files)

    # ---------------------------------------------------------------- read

    def _held(self, merged: str, files: Iterable[tuple[Batch, pafs.FileInfo]]) -> list[pafs.FileInfo]:
        """The small files with all their rows, every column the same, in the merged file as it is stored."""
        waiting: dict[Batch, list[pafs.FileInfo]] = {}
        for batch, info in files:
            waiting.setdefault(batch, []).append(info)
        held: list[pafs.FileInfo] = []
        with self.fs.open_input_file(merged) as handle:
            parquet = pq.ParquetFile(handle)
            for index in range(parquet.num_row_groups):
                held += self._held_in(parquet.read_row_group(index), waiting)
        return held

    def _held_in(self, rows: pa.Table, waiting: dict[Batch, list[pafs.FileInfo]]) -> list[pafs.FileInfo]:
        starts: dict[Batch, list[int]] = {}
        for batch, start in _batch_starts(rows):
            starts.setdefault(batch, []).append(start)
        held = []
        candidates = [(batch, info) for batch in starts for info in waiting.get(batch, ())]
        for (batch, info), (_, table) in zip(
            candidates, self._read([info for _, info in candidates]), strict=True
        ):
            length = table.num_rows
            found = next((at for at in starts[batch] if rows.slice(at, length).equals(table)), None)
            if found is not None:
                starts[batch].remove(found)
                starts[batch].append(found + length)  # a copy of the same batch may follow
                waiting[batch].remove(info)
                held.append(info)
        return held

    def _read(
        self, files: Sequence[pafs.FileInfo], columns: list[str] | None = None
    ) -> Iterator[tuple[pafs.FileInfo, pa.Table]]:
        def read(info: pafs.FileInfo) -> pa.Table:
            with self.fs.open_input_file(info.path) as handle:
                content = handle.read_buffer()  # one request, not one per column
            return pq.ParquetFile(pa.BufferReader(content)).read(columns=columns, use_threads=False)

        with ThreadPoolExecutor(PARALLEL_FILES) as pool:
            for some in _portions(files):
                yield from zip(some, pool.map(read, some), strict=True)


def _portions(files: Sequence[pafs.FileInfo]) -> Iterator[list[pafs.FileInfo]]:
    """What is read at the same time: many small files, or a few large ones."""
    portion: list[pafs.FileInfo] = []
    for info in files:
        too_large = sum(other.size for other in portion) + info.size > PARALLEL_FILE_BYTES
        if portion and (too_large or len(portion) == PARALLEL_FILES):
            yield portion
            portion = []
        portion.append(info)
    if portion:
        yield portion


def _batch_starts(rows: pa.Table) -> Iterator[tuple[Batch, int]]:
    """Each batch and its first row; a small file is one batch, so its rows are next to each other."""
    batches = zip(rows["_topic"].to_pylist(), rows["_ingested_at"].cast(pa.int64()).to_pylist(), strict=True)
    start = 0
    for batch, group in groupby(batches):
        yield batch, start
        start += sum(1 for _ in group)


def _only_batch(table: pa.Table) -> Batch | None:
    batches = [batch for batch, _ in _batch_starts(table)]
    return batches[0] if len(batches) == 1 else None
