"""Delta Lake sink (delta-rs): MERGE planning, idempotent commits, schema evolution, upkeep.

Exactly-once effect
-------------------
* Every MERGE commit also records, as Delta *transaction identifiers* (``txn`` actions,
  appId ``kafka/<topic>/<partition>``), the last Kafka offset it contains. The Delta
  commit is atomic, so the data and "how far we got" can never disagree. On start, and
  before each batch, offsets at or below the stored version are skipped: a replay after a
  crash between the table commit and the Kafka commit changes nothing. After a Delta
  RESTORE they are the ones of the version that was restored (`DeltaSink._find_applied_state`).
* The MERGE only touches a row when the incoming event is newer than the stored one
  (``s._cdc_position > t._cdc_position``, the *position guard*), so duplicates re-emitted
  by Debezium after a connector restart (new Kafka offsets, old positions) are no-ops.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import pyarrow as pa
from deltalake import CommitProperties, DeltaTable, Transaction, WriterProperties
from deltalake.exceptions import CommitFailedError, DeltaError, TableNotFoundError
from deltalake.schema import Schema as DeltaSchema

from cdc_applier.batch import FLAG_PREFIX, Prepared
from cdc_applier.config import (
    META_DELETED,
    META_DELETED_AT,
    META_OP,
    META_POSITION,
    META_PROCESSED_AT,
    META_SOURCE,
    META_SOURCE_TS,
    EngineOptions,
    TableConfig,
)

log = logging.getLogger(__name__)

POSITIONS_KEY = "cdc_applier.positions"
DEFAULT_TABLE_PROPERTIES = {
    # hot tables commit often: keep the log short and checkpoints frequent
    "delta.logRetentionDuration": "interval 7 days",
    "delta.deletedFileRetentionDuration": "interval 1 days",
    "delta.checkpointInterval": "50",
}
SOFT_DELETE_COLUMNS = (
    META_DELETED,
    META_DELETED_AT,
    META_OP,
    META_POSITION,
    META_SOURCE_TS,
    META_PROCESSED_AT,
    META_SOURCE,
)
HISTORY_DEPTH = 100
RESTORE = "RESTORE"
NOTHING_APPLIED = -1  # as an offset: the table knows the partition, but its rows have nothing of it


class SchemaChangeError(RuntimeError):
    """An incoming column type cannot be stored in the existing table column."""


class RestoredTableError(RuntimeError):
    """The applier cannot go on from the rows that a RESTORE brought back."""


@dataclass(frozen=True)
class AppliedState:
    """The version of the table whose offsets fit its rows, and the last commit of the applier in it."""

    table: DeltaTable | None
    commit: dict[str, Any] | None


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def app_id(topic: str, partition: int) -> str:
    return f"kafka/{topic}/{partition}"


def _positions_json(positions: dict[int, str]) -> str:
    return json.dumps({str(p): v for p, v in positions.items()})


def _last_progress(history: Iterable[dict[str, Any]], version: int) -> dict[str, Any] | None:
    """The newest commit up to ``version`` that moved the offsets: one of the applier, or a RESTORE."""
    commits = (c for c in history if c["version"] <= version)
    return next((c for c in commits if POSITIONS_KEY in c or c.get("operation") == RESTORE), None)


def _cast_exactly(values: pa.ChunkedArray, wanted: pa.DataType) -> pa.ChunkedArray:
    result = values.cast(wanted, safe=True)
    rounds = pa.types.is_decimal(values.type) and pa.types.is_floating(wanted)  # "safe" allows it
    if rounds and result.cast(values.type) != values:
        raise pa.ArrowInvalid(f"{wanted} does not hold all their digits")
    return result


def _offset_or_none_seen(value: int | None) -> int:
    return NOTHING_APPLIED if value is None else value


@dataclass(frozen=True)
class Clause:
    kind: str  # update | delete | insert
    predicate: str | None
    assignments: dict[str, str] | None = None


@dataclass(frozen=True)
class MergePlan:
    predicate: str
    clauses: tuple[Clause, ...]


@dataclass(frozen=True)
class MergePlanner:
    """Builds the MERGE statement of one table (pure SQL generation, unit tested)."""

    key_columns: Sequence[str]
    delete_mode: str
    position_guard: bool

    def plan(self, source_columns: Sequence[str], flagged: Iterable[str]) -> MergePlan:
        """``source_columns``: MERGE source columns that exist in the target (no flag columns)."""
        if not self.key_columns:
            raise ValueError("a MERGE needs at least one key column")
        flagged = set(flagged)
        upsert = {
            quote_identifier(c): self._upsert_value(c, flagged)
            for c in source_columns
            if c not in self.key_columns
        }
        insert = {quote_identifier(c): self._source(c) for c in source_columns}
        if self.delete_mode == "hard":
            clauses = (
                Clause("delete", self._guarded(self._is_delete())),
                Clause("update", self._guarded(self._is_not_delete()), upsert),
                Clause("insert", self._is_not_delete(), insert),
            )
        else:
            tombstone = {quote_identifier(c): self._source(c) for c in SOFT_DELETE_COLUMNS}
            clauses = (
                Clause("update", self._guarded(self._is_delete()), tombstone),
                Clause("update", self._guarded(self._is_not_delete()), upsert),
                Clause("insert", None, insert),
            )
        return MergePlan(self._join_predicate(), clauses)

    def _join_predicate(self) -> str:
        """The key alone. A partition column outside the key can have another value in the table, and a
        delete does not carry it: matching on it too would leave the old row where it is."""
        return " AND ".join(f"t.{quote_identifier(c)} = {self._source(c)}" for c in self.key_columns)

    @staticmethod
    def _source(column: str) -> str:
        return f"s.{quote_identifier(column)}"

    def _is_delete(self) -> str:
        return f"{self._source(META_OP)} = 'd'"

    def _is_not_delete(self) -> str:
        return f"{self._source(META_OP)} <> 'd'"

    def _guarded(self, predicate: str) -> str:
        if not self.position_guard:
            return predicate
        target = f"t.{quote_identifier(META_POSITION)}"
        return f"{predicate} AND ({target} IS NULL OR {self._source(META_POSITION)} > {target})"

    def _upsert_value(self, column: str, flagged: set[str]) -> str:
        if column not in flagged:
            return self._source(column)
        flag = self._source(FLAG_PREFIX + column)
        return f"CASE WHEN {flag} THEN t.{quote_identifier(column)} ELSE {self._source(column)} END"


@dataclass
class ApplyResult:
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0
    version: int | None = None
    skipped: bool = False


class DeltaSink:
    def __init__(
        self,
        table: TableConfig,
        uri: str,
        storage_options: dict[str, str],
        engine: EngineOptions,
        position_guard: bool,
    ):
        self.cfg = table
        self.uri = uri
        self.storage_options = storage_options
        self.engine = engine
        self.position_guard = position_guard
        self.delta_table: DeltaTable | None = None
        self.applied = AppliedState(None, None)
        self.partitions: set[int] = set()  # all of the topic: a commit after a RESTORE names every one
        self.load()

    def load(self) -> None:
        try:
            self.delta_table = DeltaTable(self.uri, storage_options=self.storage_options or None)
        except TableNotFoundError:
            self.delta_table = None
        self._find_applied_state()

    def _find_applied_state(self) -> None:
        """A RESTORE brings old rows back but keeps the newest offsets: then the restored version tells."""
        self.applied = AppliedState(None, None)
        if self.delta_table is None:
            return
        table, version = self.delta_table, self.delta_table.version()
        commit = _last_progress(table.history(HISTORY_DEPTH), version)
        while commit is not None and POSITIONS_KEY not in commit:
            table = self._restored_version(commit)
            # asked of the newest version: delta-rs gives an old one the newer commits too, with wrong numbers
            commit = _last_progress(self.delta_table.history(), table.version()) or {POSITIONS_KEY: "{}"}
        self.applied = AppliedState(table, commit)

    def _restored_version(self, restore: dict[str, Any]) -> DeltaTable:
        """The version whose rows the commit ``restore`` brought back; delta-rs notes it by number or time."""
        parameters = restore.get("operationParameters") or {}
        version, datetime_ms = parameters.get("version"), parameters.get("datetime", "")
        try:
            table = DeltaTable(self.uri, storage_options=self.storage_options or None)
            if version is None:
                table.load_as_version(dt.datetime.fromtimestamp(int(datetime_ms) / 1000, dt.UTC))
                version = min(table.version(), restore["version"] - 1)
            table.load_as_version(int(version))
        except (DeltaError, TypeError, ValueError) as exc:
            raise RestoredTableError(
                f"table {self.cfg.name}: version {restore['version']} restored an older one ({parameters}) "
                f"that cannot be read ({exc}), so the offsets of its rows are unknown: rebuild the table "
                "(see README, failure scenarios)"
            ) from None
        log.warning(
            "table %s was restored to version %d: going on from the offsets of that version",
            self.cfg.name,
            table.version(),
        )
        return table

    def applied_offset(self, partition: int) -> int | None:
        """``NOTHING_APPLIED``: only versions after the restored one have something of the partition."""
        if self.applied.table is None or self.delta_table is None:
            return None
        transaction = app_id(self.cfg.topic, partition)
        offset = self.applied.table.transaction_version(transaction)
        if offset is None and self.delta_table.transaction_version(transaction) is not None:
            return NOTHING_APPLIED
        return offset

    def has_applied(self) -> bool:
        """Whether the table says what it contains."""
        return self.applied.commit is not None

    def last_positions(self) -> dict[int, str]:
        """Per-partition last source position recorded by the latest applier commit."""
        commit = self.applied.commit
        if commit is None:
            return {}
        try:
            return {int(p): v for p, v in json.loads(commit[POSITIONS_KEY]).items()}
        except (ValueError, TypeError):
            return {}

    def version(self) -> int | None:
        return None if self.delta_table is None else self.delta_table.version()

    def _writer_properties(self) -> WriterProperties:
        compression: Any = (
            "UNCOMPRESSED" if self.engine.compression == "none" else self.engine.compression.upper()
        )
        return WriterProperties(compression=compression, compression_level=self.engine.compression_level)

    def _create(self, schema: pa.Schema) -> None:
        fields = [
            pa.field(f.name, f.type, nullable=True) for f in schema if not f.name.startswith(FLAG_PREFIX)
        ]
        properties = dict(DEFAULT_TABLE_PROPERTIES)
        properties.update(self.cfg.table_properties)
        DeltaTable.create(
            self.uri,
            schema=pa.schema(fields),
            mode="ignore",
            partition_by=list(self.cfg.partition_by) or None,
            configuration=properties,
            storage_options=self.storage_options or None,
            name=self.cfg.name,
        )
        log.info("created Delta table %s at %s", self.cfg.name, self.uri)
        self.load()

    def _conform(self, source: pa.Table) -> pa.Table:
        """Add new columns to the table (nullable) and cast source columns to the table types."""
        target = self._add_new_columns(source.schema)
        for index, field in enumerate(source.schema):
            if field.name in target.names and field.type != target.field(field.name).type:
                source = self._cast_column(source, index, field, target.field(field.name).type)
        return source

    def _add_new_columns(self, source_schema: pa.Schema) -> pa.Schema:
        assert self.delta_table is not None
        target = pa.schema(self.delta_table.schema().to_arrow())
        new = [
            pa.field(f.name, f.type, nullable=True)
            for f in source_schema
            if f.name not in target.names and not f.name.startswith(FLAG_PREFIX)
        ]
        if not new:
            return target
        log.warning(
            "table %s: adding column(s) %s", self.cfg.name, ", ".join(f"{f.name} {f.type}" for f in new)
        )
        self.delta_table.alter.add_columns(list(DeltaSchema.from_arrow(pa.schema(new)).fields))
        self.delta_table.update_incremental()
        return pa.schema(self.delta_table.schema().to_arrow())

    def _cast_column(self, source: pa.Table, index: int, field: pa.Field, wanted: pa.DataType) -> pa.Table:
        try:
            return source.set_column(index, field.name, _cast_exactly(source[field.name], wanted))
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as exc:
            raise SchemaChangeError(
                f"table {self.cfg.name}: column {field.name!r} arrives as {field.type} but the table has "
                f"{wanted} ({exc}); rebuild the table (new path + resnapshot) "
                "after an incompatible type change"
            ) from None

    def apply(
        self, prepared: Prepared, offsets: dict[int, int], positions: dict[int, str] | None = None
    ) -> ApplyResult:
        source = prepared.table
        assert source is not None and source.num_rows > 0
        if self.delta_table is None:
            self._create(source.schema)
        source = self._conform(source)
        planner = MergePlanner(prepared.key_columns, self.cfg.delete_mode, self.position_guard)
        plan = planner.plan(
            [c for c in source.column_names if not c.startswith(FLAG_PREFIX)], prepared.flagged
        )
        attempts = self.engine.commit_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                return self._merge(source, plan, offsets, positions or {})
            except CommitFailedError as exc:
                if attempt == attempts:
                    raise
                log.warning(
                    "table %s: commit conflict (%s), retry %d/%d", self.cfg.name, exc, attempt, attempts - 1
                )
            skipped = self._skipped_after_conflict(attempt, offsets)
            if skipped is not None:
                return skipped
        raise AssertionError("unreachable")

    def _skipped_after_conflict(self, attempt: int, offsets: dict[int, int]) -> ApplyResult | None:
        """After a conflict: another writer may already have committed these offsets."""
        assert self.delta_table is not None
        partitions = self.partitions | offsets.keys()
        before = {p: _offset_or_none_seen(self.applied_offset(p)) for p in partitions}
        time.sleep(min(0.2 * attempt, 2.0))
        self.delta_table.update_incremental()
        self._find_applied_state()
        if any(_offset_or_none_seen(self.applied_offset(p)) < offset for p, offset in before.items()):
            raise RestoredTableError(
                f"table {self.cfg.name} was restored to an older version while the applier was running, and "
                "the messages in between are read already: start the applier again to get them"
            )
        if all(_offset_or_none_seen(self.applied_offset(p)) >= o for p, o in offsets.items()):
            return ApplyResult(skipped=True, version=self.delta_table.version())
        return None

    def _merge(
        self, source: pa.Table, plan: MergePlan, offsets: dict[int, int], positions: dict[int, str]
    ) -> ApplyResult:
        assert self.delta_table is not None
        merger = self.delta_table.merge(
            source,
            predicate=plan.predicate,
            source_alias="s",
            target_alias="t",
            writer_properties=self._writer_properties(),
            streamed_exec=self.engine.streamed_exec,
            commit_properties=self._commit_properties(source.num_rows, offsets, positions),
        )
        for clause in plan.clauses:
            merger = self._add_clause(merger, clause)
        metrics = merger.execute()
        self.delta_table.update_incremental()
        self.applied = AppliedState(self.delta_table, {POSITIONS_KEY: _positions_json(positions)})
        inserted = metrics.get("num_target_rows_inserted", 0)
        updated = metrics.get("num_target_rows_updated", 0)
        deleted = metrics.get("num_target_rows_deleted", 0)
        return ApplyResult(
            inserted=inserted,
            updated=updated,
            deleted=deleted,
            unchanged=metrics.get("num_source_rows", source.num_rows) - inserted - updated - deleted,
            version=self.delta_table.version(),
        )

    def _commit_properties(
        self, rows: int, offsets: dict[int, int], positions: dict[int, str]
    ) -> CommitProperties:
        return CommitProperties(
            app_transactions=[
                Transaction(app_id=app_id(self.cfg.topic, p), version=v)
                for p, v in self._offsets_to_store(offsets).items()
            ],
            custom_metadata={
                "cdc_applier.table": self.cfg.name,
                "cdc_applier.rows": str(rows),
                POSITIONS_KEY: _positions_json(positions),
            },
        )

    def _offsets_to_store(self, offsets: dict[int, int]) -> dict[int, int]:
        """Those of the batch. The first commit after a RESTORE makes the newest version count again, so it
        also replaces the offsets from before the RESTORE that this version has of the other partitions."""
        partitions = set(offsets)
        if self.applied.table is not self.delta_table:
            partitions |= self.partitions
        applied = {p: self.applied_offset(p) for p in sorted(partitions)}
        return {
            p: max(offsets.get(p, NOTHING_APPLIED), _offset_or_none_seen(offset))
            for p, offset in applied.items()
            if p in offsets or offset is not None
        }

    @staticmethod
    def _add_clause(merger: Any, clause: Clause) -> Any:
        if clause.kind == "delete":
            return merger.when_matched_delete(predicate=clause.predicate)
        if clause.kind == "update":
            return merger.when_matched_update(clause.assignments or {}, predicate=clause.predicate)
        return merger.when_not_matched_insert(clause.assignments or {}, predicate=clause.predicate)

    def maintain(
        self,
        strategy: str,
        target_size_mb: int,
        key_columns: Sequence[str],
        vacuum_retention_hours: int | None,
        optimize: bool = True,
    ) -> dict[str, Any]:
        if self.delta_table is None:
            return {"skipped": "table does not exist"}
        result: dict[str, Any] = {}
        if optimize:
            metrics = self._optimize(strategy, target_size_mb * 1024 * 1024, key_columns)
            result["files_added"] = metrics.get("numFilesAdded", 0)
            result["files_removed"] = metrics.get("numFilesRemoved", 0)
        if vacuum_retention_hours is not None:
            removed = self.delta_table.vacuum(
                retention_hours=vacuum_retention_hours, dry_run=False, enforce_retention_duration=False
            )
            result["files_vacuumed"] = len(removed)
        self.delta_table.create_checkpoint()
        self.delta_table.cleanup_metadata()
        self.delta_table.update_incremental()
        result["version"] = self.delta_table.version()
        return result

    def _optimize(self, strategy: str, target_size: int, key_columns: Sequence[str]) -> dict[str, Any]:
        assert self.delta_table is not None
        if strategy == "zorder" and key_columns:
            return self.delta_table.optimize.z_order(
                list(key_columns), target_size=target_size, writer_properties=self._writer_properties()
            )
        return self.delta_table.optimize.compact(
            target_size=target_size, writer_properties=self._writer_properties()
        )
