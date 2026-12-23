"""The files of the lake: MinIO, S3, or a folder on this computer. Read only.

    PORTAL_LAKE_URI          s3://<bucket> (or a folder on this computer). Without it: not connected
    PORTAL_LAKE_ENDPOINT     http://localhost:9000 for MinIO; empty for AWS
    PORTAL_LAKE_REGION       default us-east-1
    PORTAL_LAKE_ACCESS_KEY   a key that may only read; without it the AWS default chain
    PORTAL_LAKE_SECRET_KEY

A Delta table also has files with rows that were updated or deleted, so it is only ever read through its log.
"""

from __future__ import annotations

import logging
import posixpath
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.fs as pafs
import pyarrow.parquet as pq
from deltalake import DeltaTable
from deltalake.exceptions import DeltaError
from stack_lineage.lake import loaded_at

from portal_server.connectors import AwayError

log = logging.getLogger("portal_server")

LAKE_ERRORS = (OSError, ValueError, pa.ArrowException, DeltaError)
AWAY = "The lake does not answer."
REFUSED = "The lake refuses the key of the portal."
FOOTERS = 100
"""Files of one table whose footer is read, for the rows and the load. With more, both are not known."""
HISTORY = 100
# Operations that change the rows of a Delta table. OPTIMIZE and VACUUM only move files.
DATA_OPERATIONS = ("WRITE", "MERGE", "DELETE", "UPDATE", "CREATE TABLE", "CREATE OR REPLACE TABLE")


@dataclass
class Stored:
    """One table as it is in the lake."""

    format: str
    schema: pa.Schema
    rows: int | None
    bytes: int
    written: datetime | None
    dataset: Callable[[], ds.Dataset]
    loaded: datetime | None = None
    """When the rows were copied from the company system, if that was one time for all of them."""


class Store:
    """The bucket (or folder) of the lake, read only."""

    def __init__(self, settings: Mapping[str, str], uri: str):
        parts = urlsplit(uri.rstrip("/"))
        endpoint = settings.get("PORTAL_LAKE_ENDPOINT", "")
        region = settings.get("PORTAL_LAKE_REGION") or "us-east-1"
        key = settings.get("PORTAL_LAKE_ACCESS_KEY")
        secret = settings.get("PORTAL_LAKE_SECRET_KEY")
        self.delta_options: dict[str, str] = {}
        if parts.scheme != "s3":
            self.fs: pafs.FileSystem = pafs.LocalFileSystem()
            self.root = self.uri = str(Path(parts.path).resolve())
            return
        self.uri = uri.rstrip("/")
        self.root = f"{parts.netloc}{parts.path}"
        options: dict[str, Any] = {"region": region, "connect_timeout": 3, "request_timeout": 5}
        options["retry_strategy"] = pafs.AwsStandardS3RetryStrategy(max_attempts=2)
        self.delta_options = {"AWS_REGION": region, "connect_timeout": "3s", "timeout": "5s"}
        if endpoint:
            scheme, _, host = endpoint.partition("://")
            options.update(scheme=scheme, endpoint_override=host.rstrip("/"))
            self.delta_options["AWS_ENDPOINT_URL"] = endpoint.rstrip("/")
            if scheme == "http":
                self.delta_options["AWS_ALLOW_HTTP"] = "true"
        if key and secret:
            options.update(access_key=key, secret_key=secret)
            self.delta_options.update(AWS_ACCESS_KEY_ID=key, AWS_SECRET_ACCESS_KEY=secret)
        self.fs = pafs.S3FileSystem(**options)

    def check(self) -> None:
        try:
            bucket = self.root.split("/")[0] if self.delta_options else self.root
            found = self.fs.get_file_info(bucket).type
        except LAKE_ERRORS as error:
            raise away(error) from None
        if found == pafs.FileType.NotFound:
            raise AwayError("The bucket of the lake is not there.")

    def files(self, path: str, recursive: bool = False) -> list[pafs.FileInfo]:
        """The files and folders below `path`, without the ones that readers ignore (`_` and `.`)."""
        base = posixpath.join(self.root, path)
        found = self.fs.get_file_info(pafs.FileSelector(base, recursive=recursive, allow_not_found=True))
        return [info for info in found if not _hidden(info.path.removeprefix(base))]

    def table(self, path: str, live: bool) -> Stored | None:
        """None: nothing has been written. `live` tables are Delta, whatever else is in their folder."""
        base = posixpath.join(self.root, path)
        log_folder = self.fs.get_file_info(posixpath.join(base, "_delta_log"))
        if log_folder.type == pafs.FileType.Directory:
            return self._delta(path)
        return None if live else self._parquet(path, base)

    def _delta(self, path: str) -> Stored:
        table = DeltaTable(f"{self.uri}/{path}", storage_options=self.delta_options)
        actions = pa.table(table.get_add_actions(flatten=True)).to_pylist()
        rows = [action.get("num_records") for action in actions]
        dataset = table.to_pyarrow_dataset()
        written = next(
            (
                datetime.fromtimestamp(commit["timestamp"] / 1000, UTC)
                for commit in table.history(limit=HISTORY)
                if commit.get("operation") in DATA_OPERATIONS
            ),
            None,
        )
        return Stored(
            format="delta",
            schema=dataset.schema,
            rows=None if None in rows else sum(rows),
            bytes=sum(action["size_bytes"] for action in actions),
            written=written,
            dataset=lambda: dataset,
        )

    def _parquet(self, path: str, base: str) -> Stored | None:
        found = self.files(path, recursive=True)
        files = [info for info in found if info.is_file and info.path.endswith(".parquet")]
        if not files:
            return None
        files.sort(key=lambda info: (info.mtime, info.path), reverse=True)
        newest = pq.read_schema(files[0].path, filesystem=self.fs)
        folders = posixpath.dirname(files[0].path.removeprefix(f"{base}/")).split("/")
        keys = pa.schema([(part.partition("=")[0], pa.string()) for part in folders if "=" in part])
        schema = pa.unify_schemas([newest.remove_metadata(), keys])

        def dataset() -> ds.Dataset:
            return ds.dataset(
                [info.path for info in files],
                schema=schema,
                filesystem=self.fs,
                format="parquet",
                partitioning=ds.partitioning(keys, flavor="hive"),
                partition_base_dir=base,
            )

        size, written = sum(info.size for info in files), files[0].mtime
        if len(files) > FOOTERS:
            return Stored("parquet", schema, None, size, written, dataset)
        footers = [pq.read_metadata(info.path, filesystem=self.fs) for info in files]
        rows = sum(footer.num_rows for footer in footers)
        return Stored("parquet", schema, rows, size, written, dataset, loaded_at(footers))


def _hidden(relative: str) -> bool:
    return any(part.startswith(("_", ".")) for part in relative.strip("/").split("/"))


def away(error: Exception) -> AwayError:
    """What a person may know about an error: never its text, which names addresses and keys."""
    log.warning("lake: %s: %s", type(error).__name__, error)
    text = str(error)
    refused = "ACCESS_DENIED" in text or "AccessDenied" in text or "InvalidAccessKeyId" in text
    return AwayError(REFUSED if refused else AWAY)
