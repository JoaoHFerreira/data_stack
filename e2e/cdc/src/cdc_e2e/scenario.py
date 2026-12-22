"""What the test does and expects, once CDC runs: snapshot, changes, reload of one table."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from cdc_e2e.changes import CHANGES
from cdc_e2e.comparison import row_key, silver_problem
from cdc_e2e.silver import Silver
from cdc_e2e.sources import SourceDatabase
from cdc_e2e.tables import CapturedTable

CDC = Path(__file__).resolve().parents[4] / "cdc"
CONNECTOR_INSTANCE = CDC / "connectors/instances/sales/commerce_pg.env"
PUBLICATION = "dbz_commerce"
RELOADED_TABLE = "sales.orders"
# A captured table that is changed after the reloaded one, to know that CDC is past that change.
MARKER_TABLE = "sales.payments"


class ScenarioError(AssertionError):
    """CDC did not do what the test expects."""


def log(message: str) -> None:
    print(f"  {message}", flush=True)


class CdcScenario:
    """Changes the sources and waits until silver is a copy of them again."""

    def __init__(
        self,
        tables: Iterable[CapturedTable],
        sources: Mapping[str, SourceDatabase],
        silver: Silver,
        timeout: float,
        poll_interval: float = 2.0,
    ) -> None:
        self._tables = {table.source: table for table in tables}
        self._sources = sources
        self._silver = silver
        self._timeout = timeout
        self._poll_interval = poll_interval

    def run(self) -> None:
        for step in (self.check_snapshot, self.check_heartbeat, self.check_changes, self.check_reload):
            started = time.monotonic()
            print(f"{step.__name__}", flush=True)
            step()
            log(f"done in {time.monotonic() - started:.0f}s")

    def check_snapshot(self) -> None:
        """The first snapshot of every table is in silver."""
        self._wait_for_copies(self._tables.values())

    def check_heartbeat(self) -> None:
        """Debezium writes its heartbeat, which keeps the replication slot moving."""
        postgres = self._sources["postgres"]
        self._wait(
            lambda: None if postgres.read("public.debezium_heartbeat").rows else "no heartbeat row yet",
            "the heartbeat",
        )

    def check_changes(self) -> None:
        """Inserts, updates and deletes in every captured table reach silver."""
        soft_deleted_tables = [table for table in self._tables.values() if table.soft_delete]
        keys_before = {table.source: self._source_keys(table) for table in soft_deleted_tables}
        for change in CHANGES:
            self._change(change.connector, change.statement)
        self._wait_for_copies(self._tables.values())
        for table in soft_deleted_tables:
            self._check_soft_deletes(table, keys_before[table.source])

    def check_reload(self) -> None:
        """A signal repairs a table of which silver missed changes (cdc/docs/runbook.md)."""
        reloaded, marker = self._tables[RELOADED_TABLE], self._tables[MARKER_TABLE]
        # Outside the publication PostgreSQL does not send the changes: silver becomes stale.
        self._sources["postgres"].execute(f"ALTER PUBLICATION {PUBLICATION} DROP TABLE {RELOADED_TABLE}")
        try:
            self._change(
                "postgres", f"UPDATE {RELOADED_TABLE} SET notes = 'missed by CDC' WHERE order_id % 3 = 0"
            )
        finally:
            self._sources["postgres"].execute(f"ALTER PUBLICATION {PUBLICATION} ADD TABLE {RELOADED_TABLE}")
        self._change(
            "postgres", f"UPDATE {MARKER_TABLE} SET provider_reference = 'marker' WHERE payment_id % 3 = 0"
        )
        self._wait_for_copies([marker])
        stale = self._problem(reloaded)
        if stale is None:
            raise ScenarioError(
                f"silver did not miss the changes of {RELOADED_TABLE}: a reload would prove nothing"
            )
        log(f"{RELOADED_TABLE} is stale, as intended: {stale[:160]}")

        signal = reload_signal(RELOADED_TABLE)
        log(signal)
        self._change("postgres", signal)
        # Changes go on during a reload, and the rows it reads must not overwrite them.
        self._change(
            "postgres",
            f"UPDATE {RELOADED_TABLE} SET notes = 'changed during the reload' "
            f"WHERE order_id = (SELECT max(order_id) FROM {RELOADED_TABLE})",
        )
        self._wait_for_copies([reloaded])

    def _change(self, connector: str, statement: str) -> None:
        if self._sources[connector].execute(statement) < 1:
            raise ScenarioError(f"this statement changed no row, so it tests nothing: {statement}")

    def _source_keys(self, table: CapturedTable) -> set[tuple]:
        source = self._sources[table.connector].read(table.source)
        return {row_key(source, row) for row in source.rows}

    def _check_soft_deletes(self, table: CapturedTable, keys_before: set[tuple]) -> None:
        source = self._sources[table.connector].read(table.source)
        deleted = keys_before - {row_key(source, row) for row in source.rows}
        flagged = {row_key(source, row) for row in self._silver.soft_deleted_rows(table)}
        if not deleted or deleted != flagged:
            raise ScenarioError(f"{table.source}: deleted {deleted}, but silver has {flagged} as deleted")
        log(f"{table.source}: {len(flagged)} row(s) kept with _deleted")

    def _problem(self, table: CapturedTable) -> str | None:
        return silver_problem(
            self._sources[table.connector].read(table.source), self._silver.live_rows(table)
        )

    def _wait_for_copies(self, tables: Iterable[CapturedTable]) -> None:
        for table in tables:
            self._wait(lambda table=table: self._problem(table), table.source)  # type: ignore[misc]
            log(f"{table.source}: silver equals the source")

    def _wait(self, find_problem: Callable[[], str | None], what: str) -> None:
        deadline = time.monotonic() + self._timeout
        while (problem := find_problem()) is not None:
            if time.monotonic() > deadline:
                raise ScenarioError(f"{what}, after {self._timeout:.0f}s: {problem}")
            time.sleep(self._poll_interval)


def reload_signal(table: str) -> str:
    """The statement that the runbook tells an operator to run."""
    command = [sys.executable, str(CDC / "connectors/cdcctl.py"), "signal-sql", str(CONNECTOR_INSTANCE)]
    result = subprocess.run([*command, "--tables", table], check=True, capture_output=True, text=True)
    return result.stdout.strip()
