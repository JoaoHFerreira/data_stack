"""Lake I/O through Hadoop's ``FileSystem`` API (py4j): local disk and S3 (``s3a://``).

Spark reads and writes the Parquet data itself; this module lists datasets, renames the
staged files into their final names and deletes replaced files, with the same Hadoop
configuration (and credentials) Spark uses. The pure parts (path rules, partition
directories) are plain functions so they are unit-tested without a JVM.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .errors import JobRuntimeError
from .naming import parse_partition_segment
from .spec import Location

if TYPE_CHECKING:
    from pyspark.sql import SparkSession


@dataclass(frozen=True)
class DataFile:
    """A Parquet file of a dataset. ``relative`` uses ``/`` and has no leading ``/``."""

    relative: str
    partitions: tuple[tuple[str, str | None], ...]


def hadoop_uri(location: Location) -> str:
    """The URI Hadoop reads: ``s3a://bucket/key`` or ``file:///abs/path``."""
    if location.is_s3():
        return "s3a://" + location.path.strip("/")
    return "file://" + location.path


def join(root: str, relative: str) -> str:
    return f"{root.rstrip('/')}/{relative}" if relative else root


def is_hidden(relative: str) -> bool:
    return any(part.startswith(("_", ".")) for part in relative.split("/"))


def data_files(relatives: Iterable[str], uri: str) -> list[DataFile]:
    """The ``.parquet`` files among ``relatives`` with their hive partition values."""
    files = []
    keys: tuple[str, ...] | None = None
    for relative in sorted(relatives):
        if is_hidden(relative) or not relative.endswith(".parquet"):
            continue
        parts = []
        for segment in relative.split("/")[:-1]:
            parsed = parse_partition_segment(segment)
            if parsed is None:
                raise JobRuntimeError(f"{uri}: directory {segment!r} in {relative} is not a col=value partition")
            parts.append(parsed)
        these = tuple(k for k, _ in parts)
        if keys is None:
            keys = these
        elif these != keys:
            raise JobRuntimeError(
                f"{uri}: inconsistent partition directories ({'/'.join(keys) or 'none'} "
                f"vs {'/'.join(these) or 'none'} in {relative})"
            )
        files.append(DataFile(relative, tuple(parts)))
    return files


def _java_error(exc: Exception) -> str:
    text = str(exc)
    for line in text.splitlines():
        if "Exception" in line and ":" in line:
            return line.strip()
    return text.splitlines()[0] if text else type(exc).__name__


class Storage:
    """One dataset root on the Hadoop filesystem of its scheme."""

    def __init__(self, spark: SparkSession, location: Location):
        self.location = location
        self.uri = hadoop_uri(location)
        jvm: Any = spark._jvm
        self._path_class = jvm.org.apache.hadoop.fs.Path
        conf = spark._jsc.hadoopConfiguration()
        self._conf = conf
        self._file_util = jvm.org.apache.hadoop.fs.FileUtil
        try:
            self._fs = self._path(self.uri).getFileSystem(conf)
        except Exception as exc:
            raise JobRuntimeError(f"cannot open {location.uri}: {_java_error(exc)}") from exc

    def _path(self, uri: str) -> Any:
        return self._path_class(uri)

    def full(self, relative: str) -> str:
        return join(self.uri, relative)

    # ---------------------------------------------------------------- listing

    def exists(self) -> bool:
        try:
            return bool(self._fs.exists(self._path(self.uri)))
        except Exception as exc:
            raise JobRuntimeError(f"cannot read {self.location.uri}: {_java_error(exc)}") from exc

    def list_all(self, relative: str = "") -> list[str]:
        """Every file under ``relative`` (recursive), relative to the root, sorted."""
        base = self._path(self.full(relative))
        try:
            if not self._fs.exists(base):
                return []
            root_path = self._fs.makeQualified(self._path(self.uri)).toUri().getPath().rstrip("/") + "/"
            out = []
            iterator = self._fs.listFiles(base, True)
            while iterator.hasNext():
                path = iterator.next().getPath().toUri().getPath()
                if path.startswith(root_path):
                    out.append(path[len(root_path) :])
        except Exception as exc:
            raise JobRuntimeError(f"cannot list {self.location.uri}: {_java_error(exc)}") from exc
        return sorted(out)

    def list_files(self) -> list[str]:
        """Every visible file (no ``_``/``.`` path parts)."""
        return [f for f in self.list_all() if not is_hidden(f)]

    def list_data_files(self) -> list[DataFile]:
        return data_files(self.list_all(), self.location.uri)

    # ---------------------------------------------------------------- changes

    def rename(self, source: str, destination: str) -> None:
        target = self._path(self.full(destination))
        try:
            parent = target.getParent()
            if not self._fs.exists(parent):
                self._fs.mkdirs(parent)
            if not self._fs.rename(self._path(self.full(source)), target):
                raise JobRuntimeError(f"could not move {source} to {destination} in {self.location.uri}")
        except JobRuntimeError:
            raise
        except Exception as exc:
            raise JobRuntimeError(f"cannot move {source} in {self.location.uri}: {_java_error(exc)}") from exc

    def delete(self, relatives: Sequence[str]) -> int:
        """Delete files, then the partition directories they leave empty (local disk)."""
        count = 0
        parents = set()
        for relative in relatives:
            try:
                if self._fs.delete(self._path(self.full(relative)), False):
                    count += 1
            except Exception as exc:
                raise JobRuntimeError(f"cannot delete {relative}: {_java_error(exc)}") from exc
            parent = posixpath.dirname(relative)
            while parent:
                parents.add(parent)
                parent = posixpath.dirname(parent)
        for directory in sorted(parents, key=lambda d: d.count("/"), reverse=True):
            self.remove_dir_if_empty(directory)
        return count

    def copy_to_local(self, relative: str, local: str) -> None:
        try:
            dst = self._path("file://" + local)
            self._file_util.copy(
                self._fs, self._path(self.full(relative)), dst.getFileSystem(self._conf), dst, False, True, self._conf
            )
        except Exception as exc:
            raise JobRuntimeError(f"cannot copy {relative} from {self.location.uri}: {_java_error(exc)}") from exc

    def copy_from_local(self, local: str, relative: str) -> None:
        """Upload ``local`` over ``relative`` (deleting the local file)."""
        try:
            src = self._path("file://" + local)
            self._file_util.copy(
                src.getFileSystem(self._conf), src, self._fs, self._path(self.full(relative)), True, True, self._conf
            )
        except Exception as exc:
            raise JobRuntimeError(f"cannot copy {relative} to {self.location.uri}: {_java_error(exc)}") from exc

    def delete_tree(self, relative: str) -> None:
        try:
            self._fs.delete(self._path(self.full(relative)), True)
        except Exception as exc:
            raise JobRuntimeError(f"cannot delete {relative}: {_java_error(exc)}") from exc

    def remove_dir_if_empty(self, relative: str) -> None:
        directory = self._path(self.full(relative))
        try:
            if self._fs.exists(directory) and len(self._fs.listStatus(directory)) == 0:
                self._fs.delete(directory, False)
        except Exception as exc:  # pragma: no cover - a concurrent delete
            if "FileNotFoundException" not in str(exc):
                raise JobRuntimeError(f"cannot delete {relative}: {_java_error(exc)}") from exc
