"""Lake I/O with ``pyarrow.fs``: local disk and S3 through one code path.

DuckDB only computes, over Arrow data: its own S3 support is an extension that it downloads at
run time. See the DuckDB silver README, "Why pyarrow for I/O".
"""

from __future__ import annotations

import os
import posixpath
import uuid
from urllib.parse import unquote

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.fs as pafs
import pyarrow.parquet as pq

from .errors import JobRuntimeError
from .spec import Location, S3Options

# One file with a fixed name: replacing it is one atomic operation (S3 PUT, local rename), so a
# reader sees the old table or the new one, never both and never neither.
TARGET_FILE = "part-00000.parquet"
DELTA_LOG = "_delta_log"
_NULL_PARTITION = "__HIVE_DEFAULT_PARTITION__"


class Storage:
    """One dataset root on one filesystem."""

    def __init__(self, location: Location, s3: S3Options):
        self.location = location
        self.fs = make_filesystem(location, s3)

    def list_parquet(self) -> list[str]:
        """The dataset's Parquet files (relative paths), sorted; `_` and `.` entries skipped."""
        prefix = self.location.path.rstrip("/") + "/"
        try:
            infos = self.fs.get_file_info(
                pafs.FileSelector(self.location.path, recursive=True, allow_not_found=True)
            )
        except (OSError, pa.ArrowException) as exc:
            raise JobRuntimeError(f"cannot list {self.location.uri}: {exc}") from exc
        paths = [info.path.removeprefix(prefix).split("/") for info in infos]
        if any(DELTA_LOG in parts for parts in paths):
            # Its Parquet files include rows that were updated or deleted since.
            raise JobRuntimeError(f"{self.location.uri} is a Delta table; gold reads Parquet datasets")
        visible = [parts for parts in paths if not any(part.startswith(("_", ".")) for part in parts)]
        return sorted("/".join(parts) for parts in visible if parts[-1].endswith(".parquet"))

    def dataset(self) -> ds.Dataset:
        """Every row of a silver dataset; hive partition columns are strings, as in silver."""
        files = self.list_parquet()
        if not files:
            raise JobRuntimeError(f"input path has no parquet files: {self.location.uri}")
        try:
            return self._open(files)
        except (OSError, pa.ArrowException) as exc:
            raise JobRuntimeError(f"cannot read {self.location.uri}: {exc}") from exc

    def _open(self, files: list[str]) -> ds.Dataset:
        file_format = ds.ParquetFileFormat()
        fragments = [
            file_format.make_fragment(
                posixpath.join(self.location.path, relative), self.fs, _partition_expression(relative)
            )
            for relative in files
        ]
        partitions = pa.schema([(key, pa.string()) for key, _ in _partition_values(files[0])])
        schema = pa.unify_schemas([*(fragment.physical_schema for fragment in fragments), partitions])
        return ds.FileSystemDataset(fragments, schema, file_format, self.fs)

    def replace_with(self, table: pa.Table, compression: str) -> str:
        """Make ``table`` the only content of the dataset; on an error the previous one stays."""
        sink = pa.BufferOutputStream()
        pq.write_table(table, sink, compression=None if compression == "none" else compression)
        try:
            self._put(posixpath.join(self.location.path, TARGET_FILE), sink.getvalue())
        except (OSError, pa.ArrowException) as exc:
            raise JobRuntimeError(f"cannot write {self.location.uri}: {exc}") from exc
        return TARGET_FILE

    def _put(self, path: str, content: pa.Buffer) -> None:
        if self.location.is_s3:
            with self.fs.open_output_stream(path) as stream:
                stream.write(content)
            return
        os.makedirs(self.location.path, exist_ok=True)
        temporary = posixpath.join(self.location.path, f"_{uuid.uuid4()}.tmp")
        try:
            with self.fs.open_output_stream(temporary) as stream:
                stream.write(content)
            os.replace(temporary, path)
        except BaseException:
            if os.path.exists(temporary):
                os.remove(temporary)
            raise


def _partition_values(relative: str) -> list[tuple[str, str | None]]:
    values = []
    for segment in relative.split("/")[:-1]:
        key, separator, value = segment.partition("=")
        if not separator:
            raise JobRuntimeError(f"directory {segment!r} in {relative} is not a col=value partition")
        values.append((unquote(key), None if value == _NULL_PARTITION else unquote(value)))
    return values


def _partition_expression(relative: str) -> ds.Expression:
    expression = ds.scalar(True)
    for key, value in _partition_values(relative):
        expression = expression & (ds.field(key).is_null() if value is None else ds.field(key) == value)
    return expression


def make_filesystem(location: Location, s3: S3Options) -> pafs.FileSystem:
    if not location.is_s3:
        return pafs.LocalFileSystem()
    endpoint = {}
    if s3.endpoint_url:
        scheme, _, host = s3.endpoint_url.partition("://")
        endpoint = {"scheme": scheme, "endpoint_override": host.rstrip("/")}
    # No keys passed: the AWS SDK default chain reads env vars, web identity (IRSA),
    # profiles and the instance/container role.
    return pafs.S3FileSystem(region=s3.region, **endpoint)
