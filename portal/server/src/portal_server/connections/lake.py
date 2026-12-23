"""The lake (MinIO or S3): what each table really holds, and a few of its rows.

    PORTAL_LAKE_URI          s3://<bucket> (or a folder on this computer). Without it: not connected
    PORTAL_LAKE_ENDPOINT     http://localhost:9000 for MinIO; empty for AWS
    PORTAL_LAKE_REGION       default us-east-1
    PORTAL_LAKE_ACCESS_KEY   a key that may only read; without it the AWS default chain
    PORTAL_LAKE_SECRET_KEY

Batch tables are Parquet folders. CDC tables are Delta: their folder also holds rows that were updated or
deleted, so they are only ever read through their log. The catalog reads listings, file footers and the
Delta log, never rows. Rows are read when a page asks, and only the columns that a definition in
analytics/tables names as not personal.
"""

from __future__ import annotations

import logging
import posixpath
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.fs as pafs
import pyarrow.parquet as pq
from deltalake import DeltaTable
from deltalake.exceptions import DeltaError
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from stack_lineage.lake import loaded_at

from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, Json
from portal_server.pipelines import ReadError
from portal_server.words import title_of

log = logging.getLogger("portal_server")

LAKE_ERRORS = (OSError, ValueError, pa.ArrowException, DeltaError)
AWAY = "The lake does not answer."
REFUSED = "The lake refuses the key of the portal."
DEADLINE = 8.0
"""Seconds for all tables together: less than the LIMIT of the connections."""
FOOTERS = 100
"""Files of one table whose footer is read, for the rows and the load. With more, both are not known."""
HISTORY = 100
# Operations that change the rows of a Delta table. OPTIMIZE and VACUUM only move files.
DATA_OPERATIONS = ("WRITE", "MERGE", "DELETE", "UPDATE", "CREATE TABLE", "CREATE OR REPLACE TABLE")

MAX_ROWS = 20
MAX_COLUMNS = 100
MAX_TEXT = 200
MAX_STORED_BYTES = 16 * 1024 * 1024
"""Compressed bytes that one look at a table may read from the lake."""
MAX_MEMORY_BYTES = 128 * 1024 * 1024
MAX_GROUPS = 5
NEVER_SHOWN = ("_record_hash",)
"""A hash without a key over every value of the row: personal values can be guessed from it."""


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


class Lake:
    name = "lake"

    def __init__(self, store: Store, repository: Path):
        self.store, self.repository = store, repository

    def read(self, tables: Sequence[Json]) -> Additions:
        self.store.check()
        wanted = [table for table in tables if table.get("path")]
        pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="lake")
        asked = [(table, pool.submit(self._news, table)) for table in wanted]
        wait([answer for _, answer in asked], timeout=DEADLINE)
        pool.shutdown(wait=False, cancel_futures=True)
        news = {}
        for table, answer in asked:
            if not answer.done() or answer.cancelled():
                news[table["id"]] = {"unread": "The lake did not answer in time."}
            elif isinstance(error := answer.exception(), pa.ArrowInvalid):
                log.warning("lake: %s: %s", table["path"], error)
                news[table["id"]] = {"unread": "Its files cannot be read."}
            elif isinstance(error, LAKE_ERRORS):
                news[table["id"]] = {"unread": str(away(error))}
            else:
                news[table["id"]] = answer.result()
        return Additions(news)

    def _news(self, table: Json) -> Json:
        live = table["madeBy"]["engine"] == "cdc"
        stored = self.store.table(table["path"], live)
        # A table that follows a database is only written when that database changes.
        news: Json = {"changesOnly": True} if live else {}
        if stored is None:
            return {**news, "unread": "Nothing in the lake yet."}
        if stored.written:
            news["age"] = max(int((datetime.now(UTC) - stored.written).total_seconds() // 3600), 0)
        news["lake"] = {
            "format": stored.format,
            "rows": stored.rows,
            "bytes": stored.bytes,
            "written": stored.written.isoformat() if stored.written else None,
            "loaded": stored.loaded.isoformat() if stored.loaded else None,
        }
        news["columns"] = _columns(table["columns"], stored.schema)
        return news

    def routes(self) -> APIRouter:
        router = APIRouter()

        @router.get("/rows/{table_id}")
        def rows(table_id: str) -> JSONResponse:
            try:
                tables = read_catalog(self.repository)["tables"]
                table = next((table for table in tables if table["id"] == table_id), None)
                if table is None:
                    return JSONResponse({"error": "This table does not exist."}, status_code=404)
                return JSONResponse(self.preview(table))
            except (AwayError, ReadError) as error:
                return JSONResponse({"error": str(error)}, status_code=503)
            except LAKE_ERRORS as error:
                return JSONResponse({"error": str(away(error))}, status_code=503)

        return router

    def preview(self, table: Json) -> Json:
        """Some rows, or `why` there are none."""
        if not table.get("described"):
            return _nothing("Nobody has written down which columns are personal, so no row is shown.")
        stored = self.store.table(table["path"], table["madeBy"]["engine"] == "cdc")
        if stored is None:
            return _nothing("Nothing in the lake yet.")
        allowed = [
            column["name"]
            for column in table["columns"]
            if not column.get("personal") and column["name"] not in NEVER_SHOWN
        ]
        names = [name for name in allowed if name in stored.schema.names][:MAX_COLUMNS]
        hidden = len(stored.schema.names) - len(names)
        if not names:
            return _nothing("No column of this table may be shown.")
        found = _first_rows(stored.dataset(), names)
        if found is None:
            return _nothing("The files of this table are too large to take a look at.")
        columns = [
            {"name": name, "title": title_of(name), "type": _preview_type(stored.schema.field(name).type)}
            for name in names
        ]
        rows = [{name: _cell(row[name]) for name in names} for row in found]
        return {"columns": columns, "rows": rows, "hidden": hidden, "why": ""}


def _nothing(why: str) -> Json:
    return {"columns": [], "rows": [], "hidden": 0, "why": why}


def _groups(dataset: ds.Dataset) -> Iterator[ds.ParquetFileFragment]:
    """The row groups of the table, one fragment each."""
    for fragment in dataset.get_fragments():
        fragment.ensure_complete_metadata()
        for index in range(fragment.metadata.num_row_groups):
            yield fragment.subset(row_group_ids=[index])


def _first_rows(dataset: ds.Dataset, names: list[str]) -> list[Json] | None:
    """Up to MAX_ROWS rows, from row groups that are small enough. None: none of them is."""
    rows: list[Json] = []
    stored = memory = 0
    skipped = False
    for number, fragment in enumerate(_groups(dataset)):
        if len(rows) >= MAX_ROWS or number >= MAX_GROUPS:
            break
        group = fragment.metadata.row_group(fragment.row_groups[0].id)
        chunks = [group.column(index) for index in range(group.num_columns)]
        wanted = [chunk for chunk in chunks if chunk.path_in_schema.split(".")[0] in names]
        stored += sum(chunk.total_compressed_size for chunk in wanted)
        memory += sum(chunk.total_uncompressed_size for chunk in wanted)
        if stored > MAX_STORED_BYTES or memory > MAX_MEMORY_BYTES:
            skipped = True
            break
        scanner = ds.Scanner.from_fragment(fragment, schema=dataset.schema, columns=names, use_threads=False)
        rows += scanner.head(MAX_ROWS - len(rows)).to_pylist()
    return None if skipped and not rows else rows


def _cell(value: Any) -> str | int | float | None:
    if value is None or (isinstance(value, int) and not isinstance(value, bool) and abs(value) < 2**53):
        return value
    if isinstance(value, float | Decimal):
        number = float(value)
        return number if number - number == 0 else str(value)
    if isinstance(value, bytes | list | dict):
        return "(not shown)"
    if isinstance(value, datetime):
        value = value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value).lower() if isinstance(value, bool) else str(value)
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]}…"


def _preview_type(kind: pa.DataType) -> str:
    number = pa.types.is_integer(kind) or pa.types.is_floating(kind) or pa.types.is_decimal(kind)
    return "number" if number else "text"


def type_name(kind: pa.DataType) -> str:
    """The names of processors/BRONZE_JOB_SPEC.md."""
    if pa.types.is_decimal(kind):
        return f"decimal({kind.precision},{kind.scale})"
    if pa.types.is_integer(kind):
        unsigned = "u" if pa.types.is_unsigned_integer(kind) else ""
        return unsigned + {8: "tinyint", 16: "smallint", 32: "int", 64: "bigint"}[kind.bit_width]
    if pa.types.is_timestamp(kind):
        return "timestamp"
    names = {pa.float32(): "float", pa.float64(): "double", pa.bool_(): "boolean", pa.date32(): "date"}
    names |= {pa.string(): "string", pa.large_string(): "string", pa.string_view(): "string"}
    names |= {pa.binary(): "binary", pa.large_binary(): "binary", pa.binary_view(): "binary"}
    return names.get(kind, "other")


def _shown_as(kind: pa.DataType) -> str:
    if pa.types.is_date(kind) or pa.types.is_timestamp(kind):
        return "date"
    return _preview_type(kind)


def _columns(written: Sequence[Json], schema: pa.Schema) -> dict[str, Json]:
    """The real type of each column, and which ones of the definition are not in the files."""
    news: dict[str, Json] = {
        column["name"]: {"missing": True} for column in written if column["name"] not in schema.names
    }
    for field in schema:
        news[field.name] = {"type": _shown_as(field.type), "stored": type_name(field.type)}
    return news


def connect(settings: Mapping[str, str], repository: Path) -> Lake | None:
    uri = settings.get("PORTAL_LAKE_URI")
    return Lake(Store(settings, uri), repository) if uri else None
