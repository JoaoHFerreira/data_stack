"""The lake: what each table really holds, and a few of its rows.

connectors/object_store.py reads the files. The catalog reads listings, file footers and the Delta log,
never rows. Rows are read when a page asks, and only the columns that a definition in analytics/tables names
as not personal.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.dataset as ds
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from portal_server.access import rights_of
from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, Json
from portal_server.connectors.object_store import LAKE_ERRORS, Store, away
from portal_server.pipelines import ReadError
from portal_server.words import title_of

log = logging.getLogger("portal_server")

DEADLINE = 8.0
"""Seconds for all tables together: less than the LIMIT of the connections."""

MAX_ROWS = 20
MAX_COLUMNS = 100
MAX_TEXT = 200
MAX_STORED_BYTES = 16 * 1024 * 1024
"""Compressed bytes that one look at a table may read from the lake."""
MAX_MEMORY_BYTES = 128 * 1024 * 1024
MAX_GROUPS = 5
NEVER_SHOWN = ("_record_hash",)
"""A hash without a key over every value of the row: personal values can be guessed from it."""

HOW_IT_ARRIVED = ("_cdc_", "_deleted")
"""How the names of the columns begin that only say how a change reached a live table (cdc/CDC_SPEC.md)."""
DELETED = "_deleted"
"""True in a row that the source deleted and that the live table keeps. Such a row is never shown."""
WITHOUT_DELETED = "This table also keeps rows that were deleted in the source. They are not shown."
ONLY_DELETED = "In the part of this table that was read, every row was deleted in the source."


class Lake:
    kind, title = "lake", "The lake"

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
        live = table["format"] == "delta"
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
        def rows(request: Request, table_id: str) -> JSONResponse:
            try:
                tables = rights_of(request).tables(read_catalog(self.repository)["tables"])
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
        stored = self.store.table(table["path"], table["format"] == "delta")
        if stored is None:
            return _nothing("Nothing in the lake yet.")
        allowed = [
            column["name"]
            for column in table["columns"]
            if not column.get("personal")
            and column["name"] not in NEVER_SHOWN
            and not column["name"].startswith(HOW_IT_ARRIVED)
        ]
        names = [name for name in allowed if name in stored.schema.names][:MAX_COLUMNS]
        hidden = len(stored.schema.names) - len(names)
        if not names:
            return _nothing("No column of this table may be shown.")
        found = _first_rows(stored.dataset(), names)
        if found is None:
            return _nothing("The files of this table are too large to take a look at.")
        keeps_deleted = DELETED in stored.schema.names
        if keeps_deleted and not found and stored.rows != 0:
            return _nothing(ONLY_DELETED)
        columns = [
            {"name": name, "title": title_of(name), "type": _preview_type(stored.schema.field(name).type)}
            for name in names
        ]
        rows = [{name: _cell(row[name]) for name in names} for row in found]
        note = WITHOUT_DELETED if keeps_deleted else ""
        return {"columns": columns, "rows": rows, "hidden": hidden, "why": "", "note": note}


def _nothing(why: str) -> Json:
    return {"columns": [], "rows": [], "hidden": 0, "why": why, "note": ""}


def _groups(dataset: ds.Dataset) -> Iterator[ds.ParquetFileFragment]:
    """The row groups of the table, one fragment each."""
    for fragment in dataset.get_fragments():
        fragment.ensure_complete_metadata()
        for index in range(fragment.metadata.num_row_groups):
            yield fragment.subset(row_group_ids=[index])


def _first_rows(dataset: ds.Dataset, names: list[str]) -> list[Json] | None:
    """Up to MAX_ROWS rows that the source still has. None: no row group is small enough to be read."""
    read, still_there = names, None
    if DELETED in dataset.schema.names:
        read = [*names, DELETED]
        # Null: written before the table began to keep deleted rows.
        still_there = ds.field(DELETED).is_null() | (ds.field(DELETED) == False)  # noqa: E712
    rows: list[Json] = []
    stored = memory = 0
    skipped = False
    for number, fragment in enumerate(_groups(dataset)):
        if len(rows) >= MAX_ROWS or number >= MAX_GROUPS:
            break
        group = fragment.metadata.row_group(fragment.row_groups[0].id)
        chunks = [group.column(index) for index in range(group.num_columns)]
        wanted = [chunk for chunk in chunks if chunk.path_in_schema.split(".")[0] in read]
        stored += sum(chunk.total_compressed_size for chunk in wanted)
        memory += sum(chunk.total_uncompressed_size for chunk in wanted)
        if stored > MAX_STORED_BYTES or memory > MAX_MEMORY_BYTES:
            skipped = True
            break
        scanner = ds.Scanner.from_fragment(
            fragment, schema=dataset.schema, columns=names, filter=still_there, use_threads=False
        )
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
