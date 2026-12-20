"""Write Arrow record batches as a silver dataset, with the spec's file layout and modes.

- ``part-<5 digits>-<run uuid>.parquet``, under ``col=value/`` when partitioned;
- new files are always written first; old files are deleted only afterwards (safe
  overwrite); append never touches existing files.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import pyarrow as pa
import pyarrow.compute as pc

from .errors import JobRuntimeError
from .naming import partition_segment
from .storage import Storage

log = logging.getLogger(__name__)


def normalise_schema(schema: pa.Schema) -> pa.Schema:
    """Spec types: timestamp(us, UTC), plain utf8 strings."""
    fields = []
    for item in schema:
        kind = item.type
        if pa.types.is_timestamp(kind):
            kind = pa.timestamp("us", tz="UTC")
        elif pa.types.is_large_string(kind) or pa.types.is_string_view(kind):
            kind = pa.string()
        elif pa.types.is_large_binary(kind) or pa.types.is_binary_view(kind):
            kind = pa.binary()
        fields.append(pa.field(item.name, kind, nullable=True))
    return pa.schema(fields)


@dataclass
class WriteResult:
    files: list[str] = field(default_factory=list)
    rows: int = 0
    directories: set = field(default_factory=set)


class DatasetWriter:
    """Streams batches into files. Batches must arrive sorted by the partition columns."""

    def __init__(
        self,
        storage: Storage,
        run_id: str,
        partition_by: Sequence[str],
        compression: str,
        max_rows_per_file: int | None = None,
        row_group_size: int | None = None,
    ):
        self.storage = storage
        self.run_id = run_id
        self.partition_by = list(partition_by)
        self.compression = compression
        self.max_rows = max_rows_per_file
        self.row_group_size = row_group_size
        self.result = WriteResult()
        self._writer = None
        self._key: tuple | None = None
        self._rows_in_file = 0
        self._file_schema: pa.Schema | None = None

    # ----------------------------------------------------------------- public

    def write_reader(self, reader: pa.RecordBatchReader, empty_file: bool) -> WriteResult:
        schema = normalise_schema(reader.schema)
        self._file_schema = pa.schema([f for f in schema if f.name not in self.partition_by])
        try:
            for batch in reader:
                if batch.num_rows:
                    self._write_batch(batch.cast(schema) if batch.schema != schema else batch)
            if self.result.rows == 0 and empty_file and not self.partition_by:
                self._open(())
        finally:
            self._close()
        return self.result

    # ---------------------------------------------------------------- private

    def _write_batch(self, batch: pa.RecordBatch) -> None:
        if not self.partition_by:
            self._write_slice((), batch)
            return
        for start, end in _runs(batch, self.partition_by):
            piece = batch.slice(start, end - start)
            key = tuple(piece.column(name)[0].as_py() for name in self.partition_by)
            self._write_slice(key, piece.drop_columns(self.partition_by))

    def _write_slice(self, key: tuple, piece: pa.RecordBatch) -> None:
        offset = 0
        while offset < piece.num_rows:
            if self._writer is None or key != self._key or (self.max_rows and self._rows_in_file >= self.max_rows):
                self._close()
                self._open(key)
            room = piece.num_rows - offset
            if self.max_rows:
                room = min(room, self.max_rows - self._rows_in_file)
            chunk = piece.slice(offset, room)
            assert self._writer is not None
            self._writer.write_batch(chunk, row_group_size=self.row_group_size)
            self._rows_in_file += chunk.num_rows
            self.result.rows += chunk.num_rows
            offset += room

    def _open(self, key: tuple) -> None:
        directory = "/".join(partition_segment(c, v) for c, v in zip(self.partition_by, key, strict=False))
        name = f"part-{len(self.result.files):05d}-{self.run_id}.parquet"
        relative = f"{directory}/{name}" if directory else name
        self._writer = self.storage.open_writer(relative, self._file_schema, self.compression)
        self._key = key
        self._rows_in_file = 0
        self.result.files.append(relative)
        self.result.directories.add(directory)

    def _close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None


def _runs(batch: pa.RecordBatch, columns: Sequence[str]) -> Iterable[tuple[int, int]]:
    """Contiguous runs of equal partition values in a sorted batch."""
    n = batch.num_rows
    if n <= 1:
        yield 0, n
        return
    changed = None
    for name in columns:
        col = batch.column(name)
        prev, curr = col.slice(0, n - 1), col.slice(1)
        differs = pc.fill_null(pc.not_equal(prev, curr), False)
        null_flip = pc.xor(pc.is_null(prev), pc.is_null(curr))
        step = pc.or_(differs, null_flip)
        changed = step if changed is None else pc.or_(changed, step)
    assert changed is not None
    boundaries = [i + 1 for i, flag in enumerate(changed.to_pylist()) if flag]
    start = 0
    for boundary in [*boundaries, n]:
        yield start, boundary
        start = boundary


# -------------------------------------------------------------------------- commit


def existing_files(storage: Storage) -> list[str]:
    return [f.relative for f in storage.list_data_files()] if storage.exists() else []


def commit(storage: Storage, mode: str, old_files: Sequence[str], written: WriteResult) -> int:
    """Delete what the mode replaces, after the new files are complete."""
    if mode in ("overwrite", "merge"):
        doomed = [f for f in old_files if f not in written.files]
    elif mode == "overwrite_partitions":
        dirs = written.directories
        doomed = [f for f in old_files if f.rsplit("/", 1)[0] in dirs and f not in written.files]
    else:
        doomed = []
    deleted = storage.delete(doomed)
    if deleted:
        log.info("deleted %d previous file(s) from %s", deleted, storage.location.uri)
    return deleted


def check_error_if_exists(storage: Storage) -> None:
    if storage.exists() and storage.list_files():
        raise JobRuntimeError(f"target {storage.location.uri} already holds files (mode error_if_exists)")


def schema_summary(schema: pa.Schema) -> dict[str, str]:
    return {f.name: str(f.type) for f in schema}
