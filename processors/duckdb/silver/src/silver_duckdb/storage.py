"""Lake I/O with ``pyarrow.fs``: local disk and S3 through one code path.

DuckDB's own S3 support needs the ``httpfs`` extension, which DuckDB downloads from
extensions.duckdb.org at run time. That breaks the "no downloads at run time" rule of the
images and does not work behind restrictive egress, so this engine does all I/O with
pyarrow (whose S3 client is compiled in and uses the AWS default credential chain) and
uses DuckDB only for compute, over Arrow data. See README.md, "Why pyarrow for I/O".
"""

from __future__ import annotations

import contextlib
import logging
import os
import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.fs as pafs
import pyarrow.parquet as pq

from .errors import JobRuntimeError
from .naming import parse_partition_segment
from .spec import Location, S3Options

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DataFile:
    """A Parquet file of a dataset. ``relative`` uses ``/`` and has no leading ``/``."""

    relative: str
    partitions: tuple[tuple[str, str | None], ...]

    @property
    def partition_keys(self) -> tuple[str, ...]:
        return tuple(key for key, _ in self.partitions)


class Storage:
    """One dataset root on one filesystem."""

    def __init__(self, location: Location, s3: S3Options):
        self.location = location
        self.fs = make_filesystem(location, s3)
        self.root = location.path

    def full(self, relative: str) -> str:
        return posixpath.join(self.root, relative) if relative else self.root

    def exists(self) -> bool:
        info = self.fs.get_file_info(self.root)
        return info.type != pafs.FileType.NotFound

    def list_files(self) -> list[str]:
        """Every file under the root (relative paths), sorted; hidden entries skipped."""
        selector = pafs.FileSelector(self.root, recursive=True, allow_not_found=True)
        try:
            infos = self.fs.get_file_info(selector)
        except (OSError, pa.ArrowException) as exc:
            raise JobRuntimeError(f"cannot list {self.location.uri}: {exc}") from exc
        out = []
        prefix = self.root.rstrip("/") + "/"
        for info in infos:
            if info.type != pafs.FileType.File:
                continue
            relative = info.path[len(prefix) :] if info.path.startswith(prefix) else info.path
            if any(part.startswith(("_", ".")) for part in relative.split("/")):
                continue
            out.append(relative)
        return sorted(out)

    def list_data_files(self) -> list[DataFile]:
        """The dataset's Parquet files with their hive partition values."""
        files = [
            DataFile(relative, self._partition_values(relative))
            for relative in self.list_files()
            if relative.endswith(".parquet")
        ]
        self._check_same_partition_keys(files)
        return files

    def _partition_values(self, relative: str) -> tuple[tuple[str, str | None], ...]:
        values = []
        for segment in relative.split("/")[:-1]:
            parsed = parse_partition_segment(segment)
            if parsed is None:
                raise JobRuntimeError(
                    f"{self.location.uri}: directory {segment!r} in {relative} is not a col=value partition"
                )
            values.append(parsed)
        return tuple(values)

    def _check_same_partition_keys(self, files: list[DataFile]) -> None:
        if not files:
            return
        expected = files[0].partition_keys
        for data_file in files:
            if data_file.partition_keys != expected:
                raise JobRuntimeError(
                    f"{self.location.uri}: inconsistent partition directories "
                    f"({'/'.join(expected) or 'none'} vs {'/'.join(data_file.partition_keys) or 'none'} "
                    f"in {data_file.relative})"
                )

    def dataset(self, files: Sequence[DataFile]) -> tuple[ds.Dataset, pa.Schema, tuple[str, ...]]:
        """A pyarrow dataset over ``files``: union schema, partition columns as strings."""
        schemas = []
        for data_file in files:
            try:
                with self.fs.open_input_file(self.full(data_file.relative)) as handle:
                    schemas.append(pq.read_schema(handle))
            except (OSError, pa.ArrowException) as exc:
                raise JobRuntimeError(f"cannot read {data_file.relative}: {exc}") from exc
        file_schema = union_schema(schemas, [f.relative for f in files])
        partition_keys = files[0].partition_keys if files else ()
        clash = [k for k in partition_keys if k in file_schema.names]
        if clash:
            raise JobRuntimeError(f"partition column(s) {', '.join(clash)} also stored inside the files")
        partition_schema = pa.schema([(k, pa.string()) for k in partition_keys])
        full_schema = pa.schema(list(file_schema) + list(partition_schema))
        dataset = ds.dataset(
            [self.full(f.relative) for f in files],
            schema=full_schema,
            format="parquet",
            filesystem=self.fs,
            partitioning=ds.partitioning(partition_schema, flavor="hive") if partition_keys else None,
            partition_base_dir=self.root if partition_keys else None,
        )
        return dataset, full_schema, partition_keys

    def write_bytes(self, relative: str, data: bytes) -> None:
        """Write one small file, over a previous one of the same name."""
        try:
            with self._open_sink(relative) as sink:
                sink.write(data)
        except (OSError, pa.ArrowException) as exc:
            raise JobRuntimeError(f"cannot write {self.full(relative)}: {exc}") from exc

    def _open_sink(self, relative: str) -> pa.NativeFile:
        path = self.full(relative)
        try:
            if not self.location.is_s3():
                os.makedirs(posixpath.dirname(path), exist_ok=True)
            return self.fs.open_output_stream(path)
        except (OSError, pa.ArrowException) as exc:
            raise JobRuntimeError(f"cannot write {path}: {exc}") from exc

    def open_writer(self, relative: str, schema: pa.Schema, compression: str) -> pq.ParquetWriter:
        sink = self._open_sink(relative)
        return pq.ParquetWriter(sink, schema, compression=None if compression == "none" else compression)

    def delete(self, relatives: Iterable[str]) -> int:
        count = 0
        for relative in relatives:
            try:
                self.fs.delete_file(self.full(relative))
                count += 1
            except FileNotFoundError:
                pass
            except (OSError, pa.ArrowException) as exc:
                raise JobRuntimeError(f"cannot delete {relative}: {exc}") from exc
        if not self.location.is_s3():
            self._remove_empty_dirs()
        return count

    def _remove_empty_dirs(self) -> None:
        for dirpath, dirnames, filenames in os.walk(self.root, topdown=False):
            if dirpath != self.root and not dirnames and not filenames:
                with contextlib.suppress(OSError):
                    os.rmdir(dirpath)


def union_schema(schemas: Sequence[pa.Schema], names: Sequence[str]) -> pa.Schema:
    """First file's columns, then later-only columns alphabetically; types must agree."""
    if not schemas:
        return pa.schema([])
    fields: dict[str, pa.Field] = {}
    first = [f.name for f in schemas[0]]
    for schema, name in zip(schemas, names, strict=False):
        for item in schema:
            seen = fields.get(item.name)
            if seen is None:
                fields[item.name] = item.with_metadata(None).with_nullable(True)
            elif not _same_type(seen.type, item.type):
                raise JobRuntimeError(
                    f"column {item.name} has type {seen.type} in one file and {item.type} in {name}"
                )
    extra = sorted(n for n in fields if n not in first)
    return pa.schema([fields[n] for n in first + extra])


def _same_type(a: pa.DataType, b: pa.DataType) -> bool:
    string_like = (pa.types.is_string, pa.types.is_large_string, pa.types.is_string_view)
    if any(f(a) for f in string_like) and any(f(b) for f in string_like):
        return True
    return a.equals(b)


def make_filesystem(location: Location, s3: S3Options) -> pafs.FileSystem:
    if not location.is_s3():
        return pafs.LocalFileSystem()
    kwargs = {"region": s3.resolved_region()}
    if s3.endpoint_url:
        scheme, _, host = s3.endpoint_url.partition("://")
        kwargs["endpoint_override"] = host.rstrip("/")
        kwargs["scheme"] = scheme
    # No keys passed: the AWS SDK default chain reads env vars, web identity (IRSA),
    # profiles and the instance/container role.
    return pafs.S3FileSystem(**kwargs)
