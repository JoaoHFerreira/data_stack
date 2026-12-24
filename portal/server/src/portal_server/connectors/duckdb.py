"""DuckDB, a query engine inside this server: it reads gold and clean tables from the files of the lake.

PORTAL_DUCKDB   `yes`: ask the tables with DuckDB, on a computer without Trino. It needs the settings of
                the lake (object_store.py) and no other service.

Trino has users, limits and rules of its own. Here this module is the limit: a query sees gold and clean
tables but no live ones, and nothing else, neither a file nor the network nor another setting, and gets
MEMORY. It does not know which columns are personal: try_gold.py does, and asks no table that has one.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

from portal_server.connectors import CATALOG, NO_REASON, NOT_THERE, TOO_MUCH, AwayError
from portal_server.connectors.object_store import LAKE_ERRORS, Store, away

log = logging.getLogger("portal_server")

GOLD = "gold"
LAYERS = (GOLD, "silver")
MEMORY = "512MB"
CONFIG: dict[str, str | bool | int | float | list[str]] = {
    "memory_limit": MEMORY,
    "threads": 2,
    # Nothing goes to the disk of this computer.
    "max_temp_directory_size": "0MB",
    "enable_external_access": False,
    "python_enable_replacements": False,
}
STEP_SECONDS = 1.0
CANCEL_SECONDS = 2.0
ROWS_AT_ONCE = 1000

Rows = Sequence[Sequence[Any]]


class Query:
    """Work in a thread of its own, because DuckDB answers only when it is done."""

    def __init__(self, sql: str, work: Callable[[Query], None]) -> None:
        self.sql = sql
        self.rows: list[list[Any]] = []
        self.connection = duckdb.connect(config=CONFIG)
        self.is_cancelled = False
        self._error: BaseException | None = None
        self._ended = threading.Event()
        self._seen = False
        threading.Thread(target=self._run, args=(work,), name="duckdb", daemon=True).start()

    @property
    def is_running(self) -> bool:
        return not self._seen

    def advance(self) -> None:
        if self._ended.wait(STEP_SECONDS):
            self._seen = True
            if self._error:
                raise _reason(self._error) from None

    def cancel(self) -> None:
        self.is_cancelled = self._seen = True
        # Asked again: an interrupt that comes just before the query starts is forgotten.
        for _ in range(int(CANCEL_SECONDS / 0.1)):
            if self._ended.wait(0.1):
                return
            self.connection.interrupt()
        log.warning("a query of DuckDB could not be stopped")

    def _run(self, work: Callable[[Query], None]) -> None:
        try:
            work(self)
        except Exception as error:  # noqa: BLE001 - told to the one who waits
            self._error = error
        finally:
            self._ended.set()


class DuckDb:
    title = "DuckDB"

    def __init__(self, store: Store) -> None:
        self._store = store

    def registered(self) -> Query:
        def work(query: Query) -> None:
            self._store.check()
            paths = [
                (domain, name) for domain in self._folders(GOLD) for name in self._folders(f"{GOLD}/{domain}")
            ]
            for domain, name in paths:
                if query.is_cancelled:
                    return
                if stored := self._store.table(f"{GOLD}/{domain}/{name}", live=False):
                    query.rows += [[f"{GOLD}_{domain}", name, column] for column in stored.schema.names]

        return Query("", work)

    def start(self, sql: str) -> Query:
        translated, tables = _translated(sql)

        def work(query: Query) -> None:
            for number, (schema, name) in enumerate(tables):
                self._show(query.connection, number, schema, name)
            # The day of a time is its day in UTC, wherever this computer is.
            query.connection.execute("SET TimeZone = 'UTC'")
            query.connection.execute("SET lock_configuration = true")
            if query.is_cancelled:
                return
            answer = query.connection.execute(translated)
            while rows := answer.fetchmany(ROWS_AT_ONCE):
                query.rows += [list(map(_value, row)) for row in rows]

        return Query(translated, work)

    def _show(self, connection: duckdb.DuckDBPyConnection, number: int, schema: str, name: str) -> None:
        """Makes one table of the lake a table of this query, under the name that the query uses."""
        layer, _, domain = schema.partition("_")
        stored = self._store.table(f"{layer}/{domain}/{name}", live=False) if layer in LAYERS else None
        # Trino does not have the live tables (analytics/jobs/register_tables.py): neither has this engine.
        if stored is None or stored.format == "delta":
            raise AwayError(NOT_THERE)
        connection.register(f"files_{number}", stored.dataset())
        table = exp.table_(name, db=schema, catalog=CATALOG, quoted=True).sql("duckdb")
        connection.execute(f"ATTACH IF NOT EXISTS ':memory:' AS {CATALOG}")
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {table.rpartition('.')[0]}")
        connection.execute(f"CREATE VIEW {table} AS SELECT * FROM files_{number}")

    def _folders(self, path: str) -> list[str]:
        return [info.base_name for info in self._store.files(path) if not info.is_file]


def _translated(sql: str) -> tuple[str, list[tuple[str, str]]]:
    """The query as DuckDB writes it, and the schema and name of each of its tables."""
    query = sqlglot.parse_one(sql, read="trino")
    tables = sorted({(table.db, table.name) for table in query.find_all(exp.Table)})
    # In Trino the first day of the month of a date is a date. In DuckDB it is a time.
    for part in list(query.find_all(exp.DateTrunc, exp.TimestampTrunc)):
        part.replace(exp.cast(part.copy(), "date"))
    return query.sql("duckdb", pretty=True), tables


def _value(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value


def _reason(error: BaseException) -> AwayError:
    if isinstance(error, AwayError):
        return error
    if isinstance(error, duckdb.OutOfMemoryException):
        return AwayError(TOO_MUCH)
    if isinstance(error, duckdb.Error):
        log.warning("DuckDB: %s: %s", type(error).__name__, error)
        return AwayError(NO_REASON)
    if isinstance(error, LAKE_ERRORS):
        return away(error)
    log.error("DuckDB: unexpected answer", exc_info=error)
    return AwayError(NO_REASON)


def connect(settings: Mapping[str, str]) -> DuckDb | None:
    if settings.get("PORTAL_DUCKDB", "").lower() not in ("yes", "true", "1"):
        return None
    uri = settings.get("PORTAL_LAKE_URI")
    if not uri:
        raise ValueError("PORTAL_DUCKDB reads the files of the lake: it needs PORTAL_LAKE_URI")
    return DuckDb(Store(settings, uri))
