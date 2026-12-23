"""The consume -> dedup -> MERGE -> commit loop.

Invariants (see cdc/applier/AGENTS.md):

1. A Kafka offset is committed only after the Delta commit that contains it.
2. The Delta table is the source of truth for progress: each commit stores the last
   applied offset per partition (txn actions). Start offset of a partition = table offset + 1;
   the group offset only counts for a partition that the table has no offset of. Records at or
   below the table offset are never merged; ``--reset-offsets earliest`` reads them again for
   the change log.
3. One applier process per job (single writer per table): Deployment replicas=1 or
   Airflow max_active_runs=1. Partitions are assigned manually (no consumer-group
   rebalances), the group is used for committed offsets and lag monitoring only.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import signal
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, OFFSET_END, Consumer, KafkaError, KafkaException, TopicPartition

from cdc_applier.batch import prepare
from cdc_applier.changelog import ChangeLogWriter
from cdc_applier.changelog_merge import ChangeLogMerger
from cdc_applier.config import Job, TableConfig, secret_from_env
from cdc_applier.events import DERIVED_SUFFIX, ChangeEvent, EventParser, KafkaRecord
from cdc_applier.metrics import Progress
from cdc_applier.sink import ApplyResult, DeltaSink
from cdc_applier.storage import delta_storage_options, normalize

log = logging.getLogger(__name__)
FAULT_ENV = "CDC_APPLIER_FAULT"  # test hook: "after_table_commit" fails before the Kafka commit
KAFKA_TIMEOUT_SECONDS = 30
METADATA_REFRESH_SECONDS = 30
POLL_SECONDS = 0.2
MAX_MESSAGES_PER_CONSUME = 1000
NO_COMMITTED_OFFSET = -1001
# A broker that just started, or a coordinator that moves, cannot say for a while what the group committed.
# The client does not mark these as retriable.
COORDINATOR_ERRORS = frozenset(
    {
        KafkaError.COORDINATOR_NOT_AVAILABLE,
        KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
        KafkaError.NOT_COORDINATOR,
    }
)
COMMITTED_WAIT_SECONDS = 60
COMMITTED_FIRST_PAUSE_SECONDS = 0.5
COMMITTED_LONGEST_PAUSE_SECONDS = 5.0


def _may_pass(error: KafkaError) -> bool:
    return error.retriable() or error.code() in COORDINATOR_ERRORS


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class TableStats:
    target: str
    messages: int = 0
    replayed_skipped: int = 0
    tombstones: int = 0
    skipped_ops: int = 0
    deduplicated: int = 0
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0
    commits: int = 0
    version: int | None = None
    changelog_files: list[str] = field(default_factory=list)
    max_lag_ms: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def add_merge(self, result: ApplyResult, events: list[ChangeEvent]) -> None:
        self.inserted += result.inserted
        self.updated += result.updated
        self.deleted += result.deleted
        self.unchanged += result.unchanged
        self.commits += 0 if result.skipped else 1
        self.version = result.version
        lag = [int(time.time() * 1000) - e.source_ts_ms for e in events if e.source_ts_ms]
        if lag:
            self.max_lag_ms = max(self.max_lag_ms or 0, *lag)


class PendingBatch:
    def __init__(self) -> None:
        self.messages: list[Any] = []
        self.started = 0.0

    def __len__(self) -> int:
        return len(self.messages)

    def add(self, message: Any) -> None:
        if not self.messages:
            self.started = time.monotonic()
        self.messages.append(message)

    def age_seconds(self) -> float:
        return time.monotonic() - self.started


class PartitionPositions:
    """Last real source position per partition; gives incremental-snapshot rows a derived one.

    ``merged``: whether the events go to the table, or only to the change log.
    """

    def __init__(self, last: dict[int, str], merged: bool = True) -> None:
        self.last = last
        self.merged = merged

    def derive(self, events: list[ChangeEvent]) -> None:
        for event in events:  # offset order within each partition
            if event.position:
                self.last[event.partition] = max(self.last.get(event.partition, ""), event.position)
            elif event.op == "r":
                self._derive_snapshot_position(event)

    def _derive_snapshot_position(self, event: ChangeEvent) -> None:
        last = self.last.get(event.partition)
        if last is None:
            if self.merged:
                log.warning(
                    "%s[%d]@%d: snapshot row before any positioned event of the partition; "
                    "it is only inserted if missing",
                    event.topic,
                    event.partition,
                    event.offset,
                )
            return
        event.position = last.rstrip(DERIVED_SUFFIX) + DERIVED_SUFFIX


class TableState:
    def __init__(self, job: Job, table: TableConfig):
        self.cfg = table
        uri = normalize(table.path)
        self.sink = DeltaSink(
            table, uri, delta_storage_options(uri, job.s3), job.engine, job.apply.position_guard
        )
        self.parser = EventParser(job.connector, table.primary_key)
        self.changelog = ChangeLogWriter(table.changelog_path, job.s3) if table.changelog_path else None
        self.applied: dict[int, int] = {}  # partition -> last applied offset (from Delta txn)
        self.positions = PartitionPositions(self.sink.last_positions())
        # for what is read again: the table's position is a later one than those rows had
        self.reread_positions = PartitionPositions({}, merged=False)
        self.key_columns: tuple[str, ...] = tuple(table.primary_key)
        self.stats = TableStats(target=table.path)

    def has(self, partition: int, offset: int) -> bool:
        """Whether the message is in the table already."""
        return offset <= self.applied.get(partition, -1)


class Applier:
    def __init__(self, job: Job, once: bool = False, reset_offsets: str | None = None):
        self.job = job
        self.once = once
        self.reset_offsets = reset_offsets
        self.stop_requested = False
        self.batches = 0
        self.tables = {t.topic: TableState(job, t) for t in job.tables}
        self.partitions: dict[tuple[str, int], int] = {}  # (topic, partition) -> next offset to read
        self.applied_offsets: dict[tuple[str, int], int] = {}  # as partitions, but only what is applied
        self.progress = Progress({t.topic: t.name for t in job.tables})
        self.drain_targets: dict[tuple[str, int], int] = {}
        self.missing_topics: list[str] = []
        self.consumer: Consumer | None = None
        self._last_optimize = time.monotonic()
        self._last_vacuum = time.monotonic()
        self._last_metadata = time.monotonic()

    def _consumer_config(self) -> dict[str, Any]:
        kafka = self.job.kafka
        conf: dict[str, Any] = {
            "bootstrap.servers": kafka.bootstrap_servers,
            "group.id": kafka.group_id,
            "client.id": f"cdc-applier-{kafka.group_id}",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "enable.partition.eof": True,
            "isolation.level": "read_committed",
            "auto.offset.reset": kafka.auto_offset_reset,
            "fetch.wait.max.ms": 100,
            "queued.max.messages.kbytes": 65536,
            "error_cb": lambda err: log.warning("kafka: %s", err),
        }
        if kafka.security_protocol:
            conf["security.protocol"] = kafka.security_protocol
        if kafka.sasl_mechanism:
            conf["sasl.mechanism"] = kafka.sasl_mechanism
            conf["sasl.username"] = secret_from_env(kafka.sasl_username_env)
            conf["sasl.password"] = secret_from_env(kafka.sasl_password_env)
        conf.update(kafka.properties)
        return conf

    def _assign(self) -> None:
        assert self.consumer is not None
        metadata = self.consumer.list_topics(timeout=KAFKA_TIMEOUT_SECONDS)
        if metadata.brokers == {}:
            raise KafkaException(f"no broker reachable at {self.job.kafka.bootstrap_servers}")
        wanted = self._new_partitions(metadata)
        if self.missing_topics:
            log.warning(
                "topic(s) not found yet (connector not deployed or no snapshot yet): %s",
                ", ".join(self.missing_topics),
            )
        if not wanted:
            return
        committed = self._committed_offsets(wanted)
        assignment = [
            self._assign_partition(tp, committed.get((tp.topic, tp.partition), NO_COMMITTED_OFFSET))
            for tp in wanted
        ]
        self.consumer.assign(self.consumer.assignment() + assignment)

    def _committed_offsets(self, wanted: list[TopicPartition]) -> dict[tuple[str, int], int]:
        """What the group committed. Waits while Kafka cannot say yet, at most ``COMMITTED_WAIT_SECONDS``;
        then, or on a stop signal, Kafka's error goes out."""
        deadline = time.monotonic() + COMMITTED_WAIT_SECONDS
        pause = COMMITTED_FIRST_PAUSE_SECONDS
        while True:
            timeout = max(1.0, min(KAFKA_TIMEOUT_SECONDS, deadline - time.monotonic()))
            try:
                return self._ask_committed(wanted, timeout)
            except KafkaException as exc:
                error = exc.args[0]
                if not _may_pass(error) or time.monotonic() + pause >= deadline:
                    raise
                log.warning("kafka: no committed offsets yet (%s); asking again in %.1f s", error, pause)
                if not self._pause(pause):
                    raise
            pause = min(pause * 2, COMMITTED_LONGEST_PAUSE_SECONDS)

    def _ask_committed(self, wanted: list[TopicPartition], timeout: float) -> dict[tuple[str, int], int]:
        assert self.consumer is not None
        answers = self.consumer.committed(wanted, timeout=timeout)
        # an error of one partition comes with no offset: not to be read as "nothing committed"
        errors = [tp.error for tp in answers if tp.error is not None]
        if errors:
            raise KafkaException(next((e for e in errors if not _may_pass(e)), errors[0]))
        return {(tp.topic, tp.partition): tp.offset for tp in answers}

    def _pause(self, seconds: float) -> bool:
        """Sleep in small steps; False as soon as a stop is requested."""
        until = time.monotonic() + seconds
        while not self.stop_requested and time.monotonic() < until:
            time.sleep(min(POLL_SECONDS, until - time.monotonic()))
        return not self.stop_requested

    def _new_partitions(self, metadata: Any) -> list[TopicPartition]:
        self.missing_topics = []
        wanted: list[TopicPartition] = []
        for topic in self.tables:
            topic_metadata = metadata.topics.get(topic)
            if topic_metadata is None or topic_metadata.error is not None:
                self.missing_topics.append(topic)
                continue
            wanted.extend(
                TopicPartition(topic, partition)
                for partition in sorted(topic_metadata.partitions)
                if (topic, partition) not in self.partitions
            )
        return wanted

    def _assign_partition(self, tp: TopicPartition, group_offset: int) -> TopicPartition:
        assert self.consumer is not None
        state = self.tables[tp.topic]
        state.sink.partitions.add(tp.partition)
        table_offset = state.sink.applied_offset(tp.partition)
        if table_offset is not None:
            state.applied[tp.partition] = table_offset
        low, high = self.consumer.get_watermark_offsets(tp, timeout=KAFKA_TIMEOUT_SECONDS)
        start, reason = self._start_offset(tp, table_offset, group_offset, (low, high))
        begin = low if start == OFFSET_BEGINNING else (high if start == OFFSET_END else start)
        applied = begin if table_offset is None else max(begin, table_offset + 1)
        self.partitions[(tp.topic, tp.partition)] = begin
        self.applied_offsets[(tp.topic, tp.partition)] = applied
        self.progress.set_backlog(tp.topic, tp.partition, max(0, high - applied))
        if self.once:
            self.drain_targets[(tp.topic, tp.partition)] = high
        log.info(
            "%s[%d]: start at %s (%s), watermarks %d..%d", tp.topic, tp.partition, begin, reason, low, high
        )
        return TopicPartition(tp.topic, tp.partition, start)

    def _start_offset(
        self, tp: TopicPartition, table_offset: int | None, group_offset: int, watermarks: tuple[int, int]
    ) -> tuple[int, str]:
        low, _ = watermarks
        state = self.tables[tp.topic]
        if self.reset_offsets == "earliest" and (table_offset is None or state.changelog is not None):
            return OFFSET_BEGINNING, f"reset to earliest, table offset {table_offset}"
        if table_offset is not None:
            self._warn_about_a_gap(tp, table_offset, watermarks)
            return max(table_offset + 1, low), f"table offset {table_offset}"
        auto_reset = self.job.kafka.auto_offset_reset
        if group_offset >= 0 and auto_reset == "earliest" and state.sink.has_applied():
            return OFFSET_BEGINNING, "the table has other partitions, but nothing of this one"
        if group_offset >= 0:
            if group_offset > low:
                log.warning(
                    "%s[%d]: the group is at offset %d, but the table does not say what it contains: "
                    "messages %d..%d are not applied. If they should be, run with --reset-offsets earliest",
                    *(tp.topic, tp.partition, group_offset, low, group_offset - 1),
                )
            return group_offset, "group offset"
        return (
            OFFSET_BEGINNING if auto_reset == "earliest" else OFFSET_END
        ), f"auto_offset_reset={auto_reset}"

    @staticmethod
    def _warn_about_a_gap(tp: TopicPartition, table_offset: int, watermarks: tuple[int, int]) -> None:
        low, high = watermarks
        if table_offset + 1 > high:
            log.error(
                "%s[%d]: table offset %d is beyond the topic end %d: was the topic recreated? "
                "Rebuild the table (see README, failure scenarios)",
                *(tp.topic, tp.partition, table_offset, high),
            )
        elif table_offset + 1 < low:
            log.warning(
                "%s[%d]: messages %d..%d left the topic and the table does not have them. Unless they were "
                "only tombstones, the table needs a new snapshot (see README, failure scenarios)",
                *(tp.topic, tp.partition, table_offset + 1, low - 1),
            )

    def _drained(self) -> bool:
        return all(self.partitions.get(tp, 0) >= high for tp, high in self.drain_targets.items())

    def run(self) -> dict[str, Any]:
        self.consumer = Consumer(self._consumer_config())
        self._install_signal_handlers()
        try:
            self._assign()
            self._last_metadata = time.monotonic()
            self._consume_until_stopped()
        finally:
            try:
                self.consumer.close()
            except Exception:
                log.debug("consumer close failed", exc_info=True)
        return self._result()

    def _consume_until_stopped(self) -> None:
        assert self.consumer is not None
        max_messages = self.job.apply.max_batch_messages
        batch = PendingBatch()
        while batch or not self._finished():
            messages = self.consumer.consume(
                num_messages=min(MAX_MESSAGES_PER_CONSUME, max_messages - len(batch)) or 1,
                timeout=self._poll_timeout(batch),
            )
            for message in messages:
                self._accept(message, batch)
            if self._is_ready(batch):
                self._flush(batch.messages)
                batch = PendingBatch()
            self._update_backlog()
            if not self.once:
                self._refresh_assignment_when_due()
                self._scheduled_maintenance()

    def _finished(self) -> bool:
        return (self.once and self._drained()) or self.stop_requested

    def _poll_timeout(self, batch: PendingBatch) -> float:
        if not batch:
            return POLL_SECONDS
        return max(0.0, min(POLL_SECONDS, self.job.apply.max_batch_seconds - batch.age_seconds()))

    def _accept(self, message: Any, batch: PendingBatch) -> None:
        error = message.error()
        if error is not None:
            self._on_consume_error(message, error)
            return
        batch.add(message)
        topic, partition = str(message.topic()), int(message.partition() or 0)
        offset = int(message.offset() or 0)
        self.partitions[(topic, partition)] = offset + 1
        if not self.tables[topic].has(partition, offset):
            self.progress.received(topic, int(message.timestamp()[1]))

    def _update_backlog(self) -> None:
        """Compare what is applied with the topic ends the fetches already reported (no request)."""
        assert self.consumer is not None
        for (topic, partition), applied in self.applied_offsets.items():
            _, high = self.consumer.get_watermark_offsets(TopicPartition(topic, partition), cached=True)
            if high >= 0:  # negative until the first fetch answers
                self.progress.set_backlog(topic, partition, max(0, high - applied))

    def _on_consume_error(self, message: Any, error: KafkaError) -> None:
        if error.code() == KafkaError._PARTITION_EOF:
            key = (str(message.topic()), int(message.partition() or 0))
            self.partitions[key] = max(self.partitions.get(key, 0), int(message.offset() or 0))
            return
        if error.fatal() or not error.retriable():
            raise KafkaException(error)
        log.warning("kafka: %s", error)

    def _is_ready(self, batch: PendingBatch) -> bool:
        if not batch:
            return False
        full = len(batch) >= self.job.apply.max_batch_messages
        due = batch.age_seconds() >= self.job.apply.max_batch_seconds
        return full or due or self.stop_requested or (self.once and self._drained())

    def _refresh_assignment_when_due(self) -> None:
        if time.monotonic() - self._last_metadata > METADATA_REFRESH_SECONDS:
            self._assign()  # new partitions / topics that appeared since
            self._last_metadata = time.monotonic()

    def _flush(self, messages: list[Any]) -> None:
        started = time.monotonic()
        processed_at = utcnow()
        by_topic: dict[str, list[Any]] = {}
        for message in messages:
            by_topic.setdefault(message.topic(), []).append(message)
        commit_offsets: dict[tuple[str, int], int] = {}
        applied: dict[str, int] = {}
        summary = []
        for topic, records in by_topic.items():
            state = self.tables[topic]
            skipped = state.stats.replayed_skipped
            line = self._apply_topic(state, records, processed_at, commit_offsets)
            applied[topic] = len(records) - (state.stats.replayed_skipped - skipped)
            if line:
                summary.append(line)
        if os.environ.get(FAULT_ENV) == "after_table_commit":
            raise RuntimeError(f"{FAULT_ENV}=after_table_commit: simulated crash before the Kafka commit")
        assert self.consumer is not None
        self.consumer.commit(
            offsets=[TopicPartition(t, p, o + 1) for (t, p), o in commit_offsets.items()], asynchronous=False
        )
        self.batches += 1
        for key, offset in commit_offsets.items():
            self.applied_offsets[key] = max(self.applied_offsets.get(key, 0), offset + 1)
        self.progress.flushed(applied)
        log.info(
            "batch %d: %d messages in %.0f ms; %s",
            self.batches,
            len(messages),
            (time.monotonic() - started) * 1000,
            "; ".join(summary) or "nothing to apply",
        )

    def _apply_topic(
        self,
        state: TableState,
        records: list[Any],
        processed_at: dt.datetime,
        commit_offsets: dict[tuple[str, int], int],
    ) -> str | None:
        """Apply one topic's records; returns the batch log summary of its MERGE, if any."""
        state.stats.messages += len(records)
        offsets: dict[int, int] = {}
        reread, fresh = self._read(state, records, offsets, commit_offsets)
        state.reread_positions.derive(reread)
        state.positions.derive(fresh)
        if state.changelog is not None and (reread or fresh):
            state.stats.changelog_files.append(state.changelog.write(reread + fresh, processed_at))
        if not fresh:
            return f"{state.cfg.name}: {len(reread)} read again for the change log" if reread else None
        if not state.key_columns:
            state.key_columns = next(
                (state.parser.key_columns(e) for e in fresh if e.key_values), state.key_columns
            )
        prepared = prepare(fresh, self.job.connector, state.key_columns, state.cfg.delete_mode, processed_at)
        for key in ("tombstones", "skipped_ops", "deduplicated"):
            setattr(state.stats, key, getattr(state.stats, key) + prepared.stats[key])
        summary = None
        if prepared.table is not None:
            result = state.sink.apply(prepared, offsets, state.positions.last)
            state.stats.add_merge(result, fresh)
            summary = (
                f"{state.cfg.name}: +{result.inserted} ~{result.updated} -{result.deleted} "
                f"={result.unchanged} v{result.version}"
            )
        for partition, offset in offsets.items():
            state.applied[partition] = max(state.applied.get(partition, -1), offset)
        return summary

    def _read(
        self,
        state: TableState,
        records: list[Any],
        offsets: dict[int, int],
        commit_offsets: dict[tuple[str, int], int],
    ) -> tuple[list[ChangeEvent], list[ChangeEvent]]:
        """(only for the change log, to apply). The table has the first ones: merging them again could bring
        old values back, see CDC_SPEC.md, section 5."""
        reread: list[ChangeEvent] = []
        fresh: list[ChangeEvent] = []
        log_again = self.reset_offsets is not None and state.changelog is not None
        for record in records:
            key = (record.topic(), record.partition())
            commit_offsets[key] = max(commit_offsets.get(key, -1), record.offset())
            if state.has(record.partition(), record.offset()):
                state.stats.replayed_skipped += 1
                if log_again:
                    reread.append(state.parser.parse(self._kafka_record(record)))
                continue
            offsets[record.partition()] = max(offsets.get(record.partition(), -1), record.offset())
            fresh.append(state.parser.parse(self._kafka_record(record)))
        return reread, fresh

    @staticmethod
    def _kafka_record(message: Any) -> KafkaRecord:
        timestamp_type, timestamp = message.timestamp()
        return KafkaRecord(
            message.topic(),
            message.partition(),
            message.offset(),
            timestamp if timestamp_type else None,
            message.key(),
            message.value(),
        )

    def _scheduled_maintenance(self) -> None:
        maintenance = self.job.maintenance
        now = time.monotonic()
        optimize = (
            maintenance.optimize_every_seconds is not None
            and now - self._last_optimize >= maintenance.optimize_every_seconds
        )
        vacuum = (
            maintenance.vacuum_every_seconds is not None
            and now - self._last_vacuum >= maintenance.vacuum_every_seconds
        )
        if not (optimize or vacuum):
            return
        for state in self.tables.values():
            try:
                result = state.sink.maintain(
                    maintenance.strategy,
                    maintenance.target_file_size_mb,
                    state.key_columns,
                    maintenance.vacuum_retention_hours if vacuum else None,
                    optimize=optimize,
                )
                log.info("maintenance %s: %s", state.cfg.name, result)
            except Exception:
                log.exception("maintenance of %s failed", state.cfg.name)
        if optimize:
            self._last_optimize = now
        if vacuum:
            self._last_vacuum = now

    def _install_signal_handlers(self) -> None:
        def handler(signum, _frame):
            if self.stop_requested:
                raise KeyboardInterrupt
            log.info("signal %d: finishing the current batch, then exiting", signum)
            self.stop_requested = True

        for sig in (signal.SIGTERM, signal.SIGINT):
            with suppress(ValueError):  # not in the main thread (tests)
                signal.signal(sig, handler)

    def _result(self) -> dict[str, Any]:
        totals = {
            k: sum(getattr(s.stats, k) for s in self.tables.values())
            for k in ("messages", "replayed_skipped", "inserted", "updated", "deleted", "unchanged")
        }
        return {
            "batches": self.batches,
            **totals,
            "missing_topics": self.missing_topics,
            "tables": {s.cfg.name: s.stats.as_dict() for s in self.tables.values()},
        }


def run_maintenance(job: Job) -> dict[str, Any]:
    maintenance = job.maintenance
    results: dict[str, dict[str, Any]] = {}
    for table in job.tables:
        uri = normalize(table.path)
        sink = DeltaSink(table, uri, delta_storage_options(uri, job.s3), job.engine, job.apply.position_guard)
        # z-order needs the key columns: from primary_key in the job (else plain compaction)
        key_columns = tuple(table.primary_key)
        results[table.name] = sink.maintain(
            maintenance.strategy,
            maintenance.target_file_size_mb,
            key_columns,
            maintenance.vacuum_retention_hours,
        )
    # After all Delta tables: the first merge of an old log can take longer than the pod may run. What is
    # merged stays merged, and the next run goes on from there.
    target_bytes = maintenance.target_file_size_mb * 1024 * 1024
    for table in job.tables:
        if table.changelog_path:
            merger = ChangeLogMerger(table.changelog_path, job.s3, target_bytes)
            results[table.name]["changelog"] = merger.run(utcnow().date())
    return {"tables": results}
