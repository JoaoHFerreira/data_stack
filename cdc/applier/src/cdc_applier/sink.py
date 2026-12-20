"""Delta Lake sink (delta-rs): MERGE planning, idempotent commits, schema evolution, upkeep.

Exactly-once effect
-------------------
* Every MERGE commit also records, as Delta *transaction identifiers* (``txn`` actions,
  appId ``kafka/<topic>/<partition>``), the last Kafka offset it contains. The Delta
  commit is atomic, so the data and "how far we got" can never disagree. On start, and
  before each batch, offsets at or below the stored version are skipped: a replay after a
  crash between the table commit and the Kafka commit changes nothing.
* The MERGE only touches a row when the incoming event is newer than the stored one
  (``s._cdc_position > t._cdc_position``, the *position guard*), so duplicates re-emitted
  by Debezium after a connector restart (new Kafka offsets, old positions) are no-ops.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import pyarrow as pa
from deltalake import CommitProperties, DeltaTable, Transaction, WriterProperties
from deltalake.exceptions import CommitFailedError, TableNotFoundError
from deltalake.schema import Schema as DeltaSchema

from cdc_applier import config as C
from cdc_applier.batch import FLAG_PREFIX, Prepared

log = logging.getLogger(__name__)

POSITIONS_KEY = "cdc_applier.positions"
DEFAULT_TABLE_PROPERTIES = {
    # hot tables commit often: keep the log short and checkpoints frequent
    "delta.logRetentionDuration": "interval 7 days",
    "delta.deletedFileRetentionDuration": "interval 1 days",
    "delta.checkpointInterval": "50",
}


class SchemaChangeError(RuntimeError):
    """An incoming column type cannot be stored in the existing table column."""


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def app_id(topic: str, partition: int) -> str:
    return f"kafka/{topic}/{partition}"


# -------------------------------------------------------------------------- merge plan


@dataclass(frozen=True)
class Clause:
    kind: str  # update | delete | insert
    predicate: str | None
    assignments: dict[str, str] | None = None


@dataclass(frozen=True)
class MergePlan:
    predicate: str
    clauses: tuple[Clause, ...]


def plan_merge(
    key_columns: Sequence[str],
    partition_by: Sequence[str],
    source_columns: Sequence[str],
    flagged: Iterable[str],
    delete_mode: str,
    position_guard: bool,
) -> MergePlan:
    """Build the MERGE statement (pure function, unit tested).

    ``source_columns``: the columns of the MERGE source that exist in the target
    (business + metadata, without the ``__unavailable__`` flags).
    """
    if not key_columns:
        raise ValueError("a MERGE needs at least one key column")
    flagged = set(flagged)
    on = " AND ".join(
        f"t.{q(c)} = s.{q(c)}" for c in list(key_columns) + [p for p in partition_by if p not in key_columns]
    )
    is_delete = f"s.{q(C.META_OP)} = 'd'"
    not_delete = f"s.{q(C.META_OP)} <> 'd'"
    guard = f"(t.{q(C.META_POSITION)} IS NULL OR s.{q(C.META_POSITION)} > t.{q(C.META_POSITION)})"

    def both(a: str) -> str:
        return f"{a} AND {guard}" if position_guard else a

    def value(column: str) -> str:
        if column in flagged:
            return f"CASE WHEN s.{q(FLAG_PREFIX + column)} THEN t.{q(column)} ELSE s.{q(column)} END"
        return f"s.{q(column)}"

    upsert = {q(c): value(c) for c in source_columns if c not in key_columns}
    insert = {q(c): f"s.{q(c)}" for c in source_columns}
    if delete_mode == "hard":
        clauses = (
            Clause("delete", both(is_delete)),
            Clause("update", both(not_delete), upsert),
            Clause("insert", not_delete, insert),
        )
    else:
        tombstone = {
            q(c): f"s.{q(c)}"
            for c in (
                C.META_DELETED,
                C.META_DELETED_AT,
                C.META_OP,
                C.META_POSITION,
                C.META_SOURCE_TS,
                C.META_PROCESSED_AT,
                C.META_SOURCE,
            )
        }
        clauses = (
            Clause("update", both(is_delete), tombstone),
            Clause("update", both(not_delete), upsert),
            Clause("insert", None, insert),
        )
    return MergePlan(on, clauses)


# --------------------------------------------------------------------------------- sink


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
        table: C.TableConfig,
        uri: str,
        storage_options: dict[str, str],
        engine: C.EngineOptions,
        position_guard: bool,
    ):
        self.cfg = table
        self.uri = uri
        self.storage_options = storage_options
        self.engine = engine
        self.position_guard = position_guard
        self.dt: DeltaTable | None = None
        self.load()

    # -- table state

    def load(self) -> None:
        try:
            self.dt = DeltaTable(self.uri, storage_options=self.storage_options or None)
        except TableNotFoundError:
            self.dt = None

    def applied_offset(self, partition: int) -> int | None:
        if self.dt is None:
            return None
        return self.dt.transaction_version(app_id(self.cfg.topic, partition))

    def last_positions(self) -> dict[int, str]:
        """Per-partition last source position recorded by the latest applier commit."""
        if self.dt is None:
            return {}
        for commit in self.dt.history(100):
            if POSITIONS_KEY in commit:
                try:
                    return {int(p): v for p, v in json.loads(commit[POSITIONS_KEY]).items()}
                except (ValueError, TypeError):
                    return {}
        return {}

    def version(self) -> int | None:
        return None if self.dt is None else self.dt.version()

    # -- writes

    def _writer_properties(self) -> WriterProperties:
        compression: Any = "UNCOMPRESSED" if self.engine.compression == "none" else self.engine.compression.upper()
        return WriterProperties(compression=compression, compression_level=self.engine.compression_level)

    def _create(self, schema: pa.Schema) -> None:
        fields = [pa.field(f.name, f.type, nullable=True) for f in schema if not f.name.startswith(FLAG_PREFIX)]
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
        assert self.dt is not None
        target = pa.schema(self.dt.schema().to_arrow())
        new = [
            pa.field(f.name, f.type, nullable=True)
            for f in source.schema
            if f.name not in target.names and not f.name.startswith(FLAG_PREFIX)
        ]
        if new:
            log.warning("table %s: adding column(s) %s", self.cfg.name, ", ".join(f"{f.name} {f.type}" for f in new))
            self.dt.alter.add_columns(list(DeltaSchema.from_arrow(pa.schema(new)).fields))
            self.dt.update_incremental()
            target = pa.schema(self.dt.schema().to_arrow())
        for index, f in enumerate(source.schema):
            if f.name in target.names:
                wanted = target.field(f.name).type
                if f.type != wanted:
                    try:
                        source = source.set_column(index, f.name, source[f.name].cast(wanted, safe=True))
                    except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as exc:
                        raise SchemaChangeError(
                            f"table {self.cfg.name}: column {f.name!r} arrives as {f.type} but the table has {wanted} "
                            f"({exc}); rebuild the table (new path + resnapshot) after an incompatible type change"
                        ) from None
        return source

    def apply(
        self, prepared: Prepared, offsets: dict[int, int], positions: dict[int, str] | None = None
    ) -> ApplyResult:
        source = prepared.table
        assert source is not None and source.num_rows > 0
        if self.dt is None:
            self._create(source.schema)
        source = self._conform(source)
        target_columns = [c for c in source.column_names if not c.startswith(FLAG_PREFIX)]
        plan = plan_merge(
            prepared.key_columns,
            self.cfg.partition_by,
            target_columns,
            prepared.flagged,
            self.cfg.delete_mode,
            self.position_guard,
        )

        attempts = self.engine.commit_retries + 1
        for attempt in range(1, attempts + 1):
            assert self.dt is not None
            versions = {p: max(o, _or(self.applied_offset(p), -1)) for p, o in offsets.items()}
            commit = CommitProperties(
                app_transactions=[
                    Transaction(app_id=app_id(self.cfg.topic, p), version=v) for p, v in versions.items()
                ],
                custom_metadata={
                    "cdc_applier.table": self.cfg.name,
                    "cdc_applier.rows": str(source.num_rows),
                    POSITIONS_KEY: json.dumps({str(p): v for p, v in (positions or {}).items()}),
                },
            )
            merger = self.dt.merge(
                source,
                predicate=plan.predicate,
                source_alias="s",
                target_alias="t",
                writer_properties=self._writer_properties(),
                streamed_exec=self.engine.streamed_exec,
                commit_properties=commit,
            )
            for clause in plan.clauses:
                if clause.kind == "delete":
                    merger = merger.when_matched_delete(predicate=clause.predicate)
                elif clause.kind == "update":
                    merger = merger.when_matched_update(clause.assignments or {}, predicate=clause.predicate)
                else:
                    merger = merger.when_not_matched_insert(clause.assignments or {}, predicate=clause.predicate)
            try:
                metrics = merger.execute()
            except CommitFailedError as exc:
                if attempt == attempts:
                    raise
                log.warning("table %s: commit conflict (%s), retry %d/%d", self.cfg.name, exc, attempt, attempts - 1)
                time.sleep(min(0.2 * attempt, 2.0))
                self.dt.update_incremental()
                if all(_or(self.applied_offset(p), -1) >= o for p, o in offsets.items()):
                    return ApplyResult(skipped=True, version=self.dt.version())
                continue
            self.dt.update_incremental()
            inserted = metrics.get("num_target_rows_inserted", 0)
            updated = metrics.get("num_target_rows_updated", 0)
            deleted = metrics.get("num_target_rows_deleted", 0)
            return ApplyResult(
                inserted=inserted,
                updated=updated,
                deleted=deleted,
                unchanged=metrics.get("num_source_rows", source.num_rows) - inserted - updated - deleted,
                version=self.dt.version(),
            )
        raise AssertionError("unreachable")

    # -- maintenance

    def maintain(
        self,
        strategy: str,
        target_size_mb: int,
        key_columns: Sequence[str],
        vacuum_retention_hours: int | None,
        optimize: bool = True,
    ) -> dict[str, Any]:
        if self.dt is None:
            return {"skipped": "table does not exist"}
        result: dict[str, Any] = {}
        if optimize:
            target_size = target_size_mb * 1024 * 1024
            if strategy == "zorder" and key_columns:
                metrics = self.dt.optimize.z_order(
                    list(key_columns), target_size=target_size, writer_properties=self._writer_properties()
                )
            else:
                metrics = self.dt.optimize.compact(target_size=target_size, writer_properties=self._writer_properties())
            result["files_added"] = metrics.get("numFilesAdded", 0)
            result["files_removed"] = metrics.get("numFilesRemoved", 0)
        if vacuum_retention_hours is not None:
            removed = self.dt.vacuum(
                retention_hours=vacuum_retention_hours, dry_run=False, enforce_retention_duration=False
            )
            result["files_vacuumed"] = len(removed)
        self.dt.create_checkpoint()
        self.dt.cleanup_metadata()
        self.dt.update_incremental()
        result["version"] = self.dt.version()
        return result


def _or(value: int | None, default: int) -> int:
    return default if value is None else value


def key_columns_of(table: C.TableConfig, discovered: list[str]) -> tuple[str, ...]:
    return tuple(table.primary_key) or tuple(discovered)
