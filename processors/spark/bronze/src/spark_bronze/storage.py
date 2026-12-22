"""Where the dataset goes, and the few file operations the writer needs.

``target.path`` is a local path, a ``file://`` URI or ``s3://bucket/prefix``. Spark and
Hadoop address S3 through the ``s3a://`` connector, so :func:`parse_location` keeps both
the path as written (reported back in the result) and the URI Hadoop uses.

The writer talks to storage only through :class:`FileSystem`, a handful of operations on
paths relative to a root. :class:`HadoopFileSystem` implements it with Hadoop's
``FileSystem`` API through py4j, so local disk and S3 share the configuration and the
credentials Spark itself uses. Tests substitute an in-memory implementation.
"""

from __future__ import annotations

import posixpath
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from spark_bronze.errors import JobRuntimeError, JobValidationError

if TYPE_CHECKING:
    from pyspark.sql import SparkSession


@dataclass(frozen=True)
class LakeLocation:
    """A dataset root: ``scheme`` is ``file`` or ``s3``; ``uri`` is what Hadoop reads."""

    scheme: str
    uri: str

    @property
    def is_s3(self) -> bool:
        return self.scheme == "s3"

    def child(self, relative: str) -> str:
        return join(self.uri, relative)


def parse_location(path: str, where: str = "target.path") -> LakeLocation:
    """Turn ``target.path`` into a :class:`LakeLocation`, rejecting what cannot be a dataset root."""
    if "://" not in path:
        return _local(Path(path).expanduser().absolute(), where, path)
    parsed = urllib.parse.urlsplit(path)
    scheme = parsed.scheme.lower()
    if parsed.query or parsed.fragment:
        raise JobValidationError(f"{where}: {path!r} must not have a query string or fragment")
    if scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            raise JobValidationError(f"{where}: {path!r} names a remote host; use file:///absolute/path")
        return _local(Path(urllib.parse.unquote(parsed.path)), where, path)
    if scheme == "s3":
        bucket, prefix = parsed.netloc, parsed.path.strip("/")
        if not bucket:
            raise JobValidationError(f"{where}: {path!r} has no bucket (use s3://bucket/prefix)")
        if not prefix:
            raise JobValidationError(
                f"{where}: {path!r} is a whole bucket; "
                "use s3://bucket/prefix so overwrite cannot empty the bucket"
            )
        return LakeLocation(scheme="s3", uri=f"s3a://{bucket}/{prefix}")
    raise JobValidationError(
        f"{where}: unsupported scheme {parsed.scheme!r} in {path!r} (use a local path, file:// or s3://)"
    )


def _local(path: Path, where: str, original: str) -> LakeLocation:
    if not path.is_absolute():
        raise JobValidationError(f"{where}: {original!r} must be an absolute path")
    normalized = posixpath.normpath(path.as_posix())
    if normalized == "/":
        raise JobValidationError(f"{where}: refusing to use the filesystem root as a dataset")
    return LakeLocation(scheme="file", uri=f"file://{normalized}")


def join(root: str, relative: str) -> str:
    return f"{root.rstrip('/')}/{relative}" if relative else root


def parent(relative: str) -> str:
    return posixpath.dirname(relative)


class FileSystem(Protocol):
    """The file operations the writer needs. Paths are absolute URIs."""

    def list_files(self, root: str) -> list[str]:
        """Every file under ``root``, recursively, relative to it; ``[]`` if it does not exist."""

    def move(self, source: str, destination: str) -> None:
        """Move one file, creating the destination's parent directories when needed."""

    def write_text(self, path: str, text: str) -> None:
        """Write one small UTF-8 file, creating its directory when needed."""

    def delete(self, path: str, recursive: bool = False) -> None:
        """Delete a file (or a directory tree with ``recursive``); a missing path is fine."""

    def remove_dir_if_empty(self, path: str) -> None:
        """Delete a directory if it holds nothing; a missing path is fine."""


class HadoopFileSystem:
    """:class:`FileSystem` over Hadoop's ``FileSystem`` API (``file://`` and ``s3a://``)."""

    def __init__(self, spark: SparkSession, root: str) -> None:
        jvm: Any = spark._jvm  # py4j gateway; PySpark has no public accessor
        self._path_class = jvm.org.apache.hadoop.fs.Path
        conf = spark._jsc.hadoopConfiguration()
        self._fs = self._path(root).getFileSystem(conf)
        self._known_dirs: set[str] = set()

    def _path(self, uri: str) -> Any:
        return self._path_class(uri)

    def list_files(self, root: str) -> list[str]:
        root_path = self._fs.makeQualified(self._path(root))
        if not self._fs.exists(root_path):
            return []
        prefix = root_path.toUri().getPath().rstrip("/") + "/"
        files = []
        iterator = self._fs.listFiles(root_path, True)
        while iterator.hasNext():
            path = iterator.next().getPath().toUri().getPath()
            if path.startswith(prefix):
                files.append(path[len(prefix) :])
        return sorted(files)

    def move(self, source: str, destination: str) -> None:
        destination_path = self._path(destination)
        directory = destination_path.getParent()
        key = directory.toString()
        if key not in self._known_dirs:
            if not self._fs.exists(directory):
                self._fs.mkdirs(directory)
            self._known_dirs.add(key)
        if not self._fs.rename(self._path(source), destination_path):
            raise JobRuntimeError(f"could not move {source} to {destination}")

    def write_text(self, path: str, text: str) -> None:
        stream = self._fs.create(self._path(path))
        try:
            stream.write(bytearray(text, "utf-8"))
        finally:
            stream.close()

    def delete(self, path: str, recursive: bool = False) -> None:
        self._fs.delete(self._path(path), recursive)

    def remove_dir_if_empty(self, path: str) -> None:
        directory = self._path(path)
        try:
            if len(self._fs.listStatus(directory)) == 0:
                self._fs.delete(directory, False)
        except Exception as exc:  # FileNotFoundException through py4j: already gone
            if "FileNotFoundException" not in str(exc):
                raise
