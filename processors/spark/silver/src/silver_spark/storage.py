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

    @property
    def partition_keys(self) -> tuple[str, ...]:
        return tuple(key for key, _ in self.partitions)


def hadoop_uri(location: Location) -> str:
    """The URI Hadoop reads: ``s3a://bucket/key`` or ``file:///abs/path``."""
    if location.is_s3():
        return "s3a://" + location.path.strip("/")
    return "file://" + location.path


def join(root: str, relative: str) -> str:
    return f"{root.rstrip('/')}/{relative}" if relative else root


def is_hidden(relative: str) -> bool:
    return any(part.startswith(("_", ".")) for part in relative.split("/"))


def _partition_values(relative: str, uri: str) -> tuple[tuple[str, str | None], ...]:
    parts = []
    for segment in relative.split("/")[:-1]:
        parsed = parse_partition_segment(segment)
        if parsed is None:
            raise JobRuntimeError(f"{uri}: directory {segment!r} in {relative} is not a col=value partition")
        parts.append(parsed)
    return tuple(parts)


def data_files(relatives: Iterable[str], uri: str) -> list[DataFile]:
    """The ``.parquet`` files among ``relatives`` with their hive partition values."""
    files: list[DataFile] = []
    for relative in sorted(relatives):
        if is_hidden(relative) or not relative.endswith(".parquet"):
            continue
        file = DataFile(relative, _partition_values(relative, uri))
        if files and file.partition_keys != files[0].partition_keys:
            raise JobRuntimeError(
                f"{uri}: inconsistent partition directories ({'/'.join(files[0].partition_keys) or 'none'} "
                f"vs {'/'.join(file.partition_keys) or 'none'} in {relative})"
            )
        files.append(file)
    return files


def _parent_directories(relative: str) -> list[str]:
    parents = []
    parent = posixpath.dirname(relative)
    while parent:
        parents.append(parent)
        parent = posixpath.dirname(parent)
    return parents


def _java_error(exc: Exception) -> str:
    text = str(exc)
    fallback = text.splitlines()[0] if text else type(exc).__name__
    return next((line.strip() for line in text.splitlines() if "Exception" in line and ":" in line), fallback)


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
            root_path = self._root_path()
            paths = self._listed_paths(base)
        except Exception as exc:
            raise JobRuntimeError(f"cannot list {self.location.uri}: {_java_error(exc)}") from exc
        return sorted(path.removeprefix(root_path) for path in paths if path.startswith(root_path))

    def _root_path(self) -> str:
        qualified = self._fs.makeQualified(self._path(self.uri))
        return qualified.toUri().getPath().rstrip("/") + "/"

    def _listed_paths(self, base: Any) -> list[str]:
        paths = []
        iterator = self._fs.listFiles(base, True)
        while iterator.hasNext():
            paths.append(iterator.next().getPath().toUri().getPath())
        return paths

    def list_files(self) -> list[str]:
        """Every visible file (no ``_``/``.`` path parts)."""
        return [f for f in self.list_all() if not is_hidden(f)]

    def list_data_files(self) -> list[DataFile]:
        return data_files(self.list_all(), self.location.uri)

    def rename(self, source: str, destination: str) -> None:
        target = self._path(self.full(destination))
        try:
            parent = target.getParent()
            if not self._fs.exists(parent):
                self._fs.mkdirs(parent)
            moved = bool(self._fs.rename(self._path(self.full(source)), target))
        except Exception as exc:
            raise JobRuntimeError(f"cannot move {source} in {self.location.uri}: {_java_error(exc)}") from exc
        if not moved:
            raise JobRuntimeError(f"could not move {source} to {destination} in {self.location.uri}")

    def delete(self, relatives: Sequence[str]) -> int:
        """Delete files, then the partition directories they leave empty (local disk)."""
        count = sum(self._delete_file(relative) for relative in relatives)
        parents = {parent for relative in relatives for parent in _parent_directories(relative)}
        for directory in sorted(parents, key=lambda d: d.count("/"), reverse=True):
            self.remove_dir_if_empty(directory)
        return count

    def _delete_file(self, relative: str) -> bool:
        try:
            return bool(self._fs.delete(self._path(self.full(relative)), False))
        except Exception as exc:
            raise JobRuntimeError(f"cannot delete {relative}: {_java_error(exc)}") from exc

    def copy_to_local(self, relative: str, local: str) -> None:
        try:
            destination = self._path("file://" + local)
            local_fs = destination.getFileSystem(self._conf)
            source = self._path(self.full(relative))
            self._file_util.copy(self._fs, source, local_fs, destination, False, True, self._conf)
        except Exception as exc:
            raise JobRuntimeError(
                f"cannot copy {relative} from {self.location.uri}: {_java_error(exc)}"
            ) from exc

    def copy_from_local(self, local: str, relative: str) -> None:
        """Upload ``local`` over ``relative`` (deleting the local file)."""
        try:
            source = self._path("file://" + local)
            local_fs = source.getFileSystem(self._conf)
            destination = self._path(self.full(relative))
            self._file_util.copy(local_fs, source, self._fs, destination, True, True, self._conf)
        except Exception as exc:
            raise JobRuntimeError(
                f"cannot copy {relative} to {self.location.uri}: {_java_error(exc)}"
            ) from exc

    def write_bytes(self, relative: str, data: bytes) -> None:
        """Write one small file, over a previous one of the same name."""
        path = self._path(self.full(relative))
        try:
            stream = self._fs.create(path, True)
            stream.write(bytearray(data))
            stream.close()  # not after a failed write: on S3, closing publishes the object
        except Exception as exc:
            raise JobRuntimeError(f"cannot write {path.toString()}: {_java_error(exc)}") from exc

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
