"""The consume -> dedup -> MERGE -> commit loop.

Invariants (see cdc/applier/AGENTS.md):

1. A Kafka offset is committed only after the Delta commit that contains it.
2. The Delta table is the source of truth for progress: each commit stores the last
   applied offset per partition (txn actions). Start offset of a partition =
   max(table offset + 1, group offset); records at or below the table offset are skipped.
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
from dataclasses import dataclass, field
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, OFFSET_END, Consumer, KafkaError, KafkaException, TopicPartition

from cdc_applier import config as C
from cdc_applier.batch import prepare
from cdc_applier.changelog import ChangeLogWriter
from cdc_applier.events import DERIVED_SUFFIX, ChangeEvent, EventParser
from cdc_applier.sink import DeltaSink
from cdc_applier.storage import delta_storage_options, normalize

log = logging.getLogger(__name__)
FAULT_ENV = "CDC_APPLIER_FAULT"  # test hook: "after_table_commit" fails before the Kafka commit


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


class TableState:
    def __init__(self, job: C.Job, table: C.TableConfig):
        self.cfg = table
        uri = normalize(table.path)
        self.sink = DeltaSink(table, uri, delta_storage_options(uri, job.s3), job.engine, job.apply.position_guard)
        self.parser = EventParser(job.connector, table.primary_key)
        self.changelog = ChangeLogWriter(table.changelog_path, job.s3) if table.changelog_path else None
        self.applied: dict[int, int] = {}  # partition -> last applied offset (from Delta txn)
        self.positions: dict[int, str] = self.sink.last_positions()  # partition -> last real position
        self.key_columns: tuple[str, ...] = tuple(table.primary_key)
        self.stats = TableStats(target=table.path)


class Applier:
    def __init__(self, job: C.Job, once: bool = False, reset_offsets: str | None = None):
        self.job = job
        self.once = once
        self.reset_offsets = reset_offsets
        self.stop_requested = False
        self.batches = 0
        self.tables = {t.topic: TableState(job, t) for t in job.tables}
        self.partitions: dict[tuple[str, int], int] = {}  # (topic, partition) -> next offset to read
        self.drain_targets: dict[tuple[str, int], int] = {}
        self.missing_topics: list[str] = []
        self.consumer: Consumer | None = None
        self._last_optimize = time.monotonic()
        self._last_vacuum = time.monotonic()

    # ------------------------------------------------------------------ kafka setup

    def _consumer_config(self) -> dict[str, Any]:
        k = self.job.kafka
        conf: dict[str, Any] = {
            "bootstrap.servers": k.bootstrap_servers,
            "group.id": k.group_id,
            "client.id": f"cdc-applier-{k.group_id}",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "enable.partition.eof": True,
            "isolation.level": "read_committed",
            "auto.offset.reset": k.auto_offset_reset,
            "fetch.wait.max.ms": 100,
            "queued.max.messages.kbytes": 65536,
            "error_cb": lambda err: log.warning("kafka: %s", err),
        }
        if k.security_protocol:
            conf["security.protocol"] = k.security_protocol
        if k.sasl_mechanism:
            conf["sasl.mechanism"] = k.sasl_mechanism
            conf["sasl.username"] = C.secret_from_env(k.sasl_username_env)
            conf["sasl.password"] = C.secret_from_env(k.sasl_password_env)
        conf.update(k.properties)
        return conf

    def _assign(self) -> None:
        assert self.consumer is not None
        metadata = self.consumer.list_topics(timeout=30)
        if metadata.brokers == {}:
            raise KafkaException(f"no broker reachable at {self.job.kafka.bootstrap_servers}")
        wanted: list[TopicPartition] = []
        self.missing_topics = []
        for topic in self.tables:
            info = metadata.topics.get(topic)
            if info is None or info.error is not None:
                self.missing_topics.append(topic)
                continue
            for partition in sorted(info.partitions):
                if (topic, partition) in self.partitions:
                    continue
                wanted.append(TopicPartition(topic, partition))
        if self.missing_topics:
            log.warning(
                "topic(s) not found yet (connector not deployed or no snapshot yet): %s",
                ", ".join(self.missing_topics),
            )
        if not wanted:
            return
        committed = {(tp.topic, tp.partition): tp.offset for tp in self.consumer.committed(wanted, timeout=30)}
        assignment = []
        for tp in wanted:
            state = self.tables[tp.topic]
            table_offset = state.sink.applied_offset(tp.partition)
            if table_offset is not None:
                state.applied[tp.partition] = table_offset
            group_offset = committed.get((tp.topic, tp.partition), -1001)
            low, high = self.consumer.get_watermark_offsets(tp, timeout=30)
            if self.reset_offsets == "earliest":
                start, why = OFFSET_BEGINNING, "reset to earliest"
                state.applied.pop(tp.partition, None)
            elif table_offset is not None:
                start = max(table_offset + 1, max(group_offset, 0))
                why = f"table offset {table_offset}"
                if table_offset + 1 > high:
                    log.error(
                        "%s[%d]: table offset %d is beyond the topic end %d: was the topic recreated? "
                        "Rebuild the table (see README, failure scenarios)",
                        tp.topic,
                        tp.partition,
                        table_offset,
                        high,
                    )
            elif group_offset >= 0:
                start, why = group_offset, "group offset"
            else:
                start = OFFSET_BEGINNING if self.job.kafka.auto_offset_reset == "earliest" else OFFSET_END
                why = f"auto_offset_reset={self.job.kafka.auto_offset_reset}"
            assignment.append(TopicPartition(tp.topic, tp.partition, start))
            begin = low if start in (OFFSET_BEGINNING,) else (high if start == OFFSET_END else start)
            self.partitions[(tp.topic, tp.partition)] = begin
            if self.once:
                self.drain_targets[(tp.topic, tp.partition)] = high
            log.info("%s[%d]: start at %s (%s), watermarks %d..%d", tp.topic, tp.partition, begin, why, low, high)
        current = self.consumer.assignment()
        self.consumer.assign(current + assignment)

    def _drained(self) -> bool:
        return all(self.partitions.get(tp, 0) >= high for tp, high in self.drain_targets.items())

    # --------------------------------------------------------------------- the loop

    def run(self) -> dict[str, Any]:
        self.consumer = Consumer(self._consumer_config())
        self._install_signal_handlers()
        try:
            self._assign()
            last_metadata = time.monotonic()
            batch: list[Any] = []
            batch_started = 0.0
            max_messages = self.job.apply.max_batch_messages
            max_seconds = self.job.apply.max_batch_seconds
            while True:
                if self.once and not batch and self._drained():
                    break
                if self.stop_requested and not batch:
                    break
                wait = 0.2 if not batch else max(0.0, min(0.2, max_seconds - (time.monotonic() - batch_started)))
                for message in self.consumer.consume(
                    num_messages=min(1000, max_messages - len(batch)) or 1, timeout=wait
                ):
                    error = message.error()
                    if error is not None:
                        if error.code() == KafkaError._PARTITION_EOF:
                            key = (str(message.topic()), int(message.partition() or 0))
                            self.partitions[key] = max(self.partitions.get(key, 0), int(message.offset() or 0))
                            continue
                        if error.fatal() or not error.retriable():
                            raise KafkaException(error)
                        log.warning("kafka: %s", error)
                        continue
                    if not batch:
                        batch_started = time.monotonic()
                    batch.append(message)
                    self.partitions[(str(message.topic()), int(message.partition() or 0))] = (
                        int(message.offset() or 0) + 1
                    )
                full = len(batch) >= max_messages
                due = bool(batch) and time.monotonic() - batch_started >= max_seconds
                if batch and (full or due or self.stop_requested or (self.once and self._drained())):
                    self._flush(batch)
                    batch = []
                if not self.once:
                    if time.monotonic() - last_metadata > 30:
                        self._assign()  # new partitions / topics that appeared since
                        last_metadata = time.monotonic()
                    self._scheduled_maintenance()
        finally:
            try:
                self.consumer.close()
            except Exception:
                log.debug("consumer close failed", exc_info=True)
        return self._result()

    def _flush(self, messages: list[Any]) -> None:
        started = time.monotonic()
        processed_at = utcnow()
        by_topic: dict[str, list[Any]] = {}
        for message in messages:
            by_topic.setdefault(message.topic(), []).append(message)
        commit_offsets: dict[tuple[str, int], int] = {}
        summary = []
        for topic, records in by_topic.items():
            state = self.tables[topic]
            stats = state.stats
            stats.messages += len(records)
            offsets: dict[int, int] = {}
            fresh: list[ChangeEvent] = []
            for record in records:
                partition, offset = record.partition(), record.offset()
                commit_offsets[(topic, partition)] = max(commit_offsets.get((topic, partition), -1), offset)
                if offset <= state.applied.get(partition, -1):
                    stats.replayed_skipped += 1
                    continue
                offsets[partition] = max(offsets.get(partition, -1), offset)
                timestamp_type, timestamp = record.timestamp()
                fresh.append(
                    state.parser.parse(
                        topic,
                        partition,
                        offset,
                        timestamp if timestamp_type else None,
                        record.key(),
                        record.value(),
                    )
                )
            if not fresh:
                continue
            self._derive_positions(state, fresh)
            if not state.key_columns:
                for event in fresh:
                    if event.key_values:
                        state.key_columns = state.parser.key_columns(event)
                        break
            if state.changelog is not None:
                stats.changelog_files.append(state.changelog.write(fresh, processed_at))
            prepared = prepare(fresh, self.job.connector, state.key_columns, state.cfg.delete_mode, processed_at)
            for key in ("tombstones", "skipped_ops", "deduplicated"):
                setattr(stats, key, getattr(stats, key) + prepared.stats[key])
            if prepared.table is not None:
                result = state.sink.apply(prepared, offsets, state.positions)
                stats.inserted += result.inserted
                stats.updated += result.updated
                stats.deleted += result.deleted
                stats.unchanged += result.unchanged
                stats.commits += 0 if result.skipped else 1
                stats.version = result.version
                lag = [int(time.time() * 1000) - e.source_ts_ms for e in fresh if e.source_ts_ms]
                if lag:
                    stats.max_lag_ms = max(stats.max_lag_ms or 0, max(lag))
                summary.append(
                    f"{state.cfg.name}: +{result.inserted} ~{result.updated} -{result.deleted} "
                    f"={result.unchanged} v{result.version}"
                )
            for partition, offset in offsets.items():
                state.applied[partition] = max(state.applied.get(partition, -1), offset)

        if os.environ.get(FAULT_ENV) == "after_table_commit":
            raise RuntimeError(f"{FAULT_ENV}=after_table_commit: simulated crash before the Kafka commit")
        assert self.consumer is not None
        self.consumer.commit(
            offsets=[TopicPartition(t, p, o + 1) for (t, p), o in commit_offsets.items()], asynchronous=False
        )
        self.batches += 1
        log.info(
            "batch %d: %d messages in %.0f ms; %s",
            self.batches,
            len(messages),
            (time.monotonic() - started) * 1000,
            "; ".join(summary) or "nothing to apply",
        )

    def _derive_positions(self, state: TableState, events: list[ChangeEvent]) -> None:
        """Give incremental-snapshot rows the position of their place in the partition."""
        for event in events:  # offset order within each partition
            if event.position:
                if event.position > state.positions.get(event.partition, ""):
                    state.positions[event.partition] = event.position
            elif event.op == "r":
                last = state.positions.get(event.partition)
                if last is None:
                    log.warning(
                        "%s[%d]@%d: snapshot row before any positioned event of the partition; "
                        "it is only inserted if missing",
                        event.topic,
                        event.partition,
                        event.offset,
                    )
                else:
                    event.position = last.rstrip(DERIVED_SUFFIX) + DERIVED_SUFFIX

    # ------------------------------------------------------------------ maintenance

    def _scheduled_maintenance(self) -> None:
        m = self.job.maintenance
        now = time.monotonic()
        optimize = m.optimize_every_seconds is not None and now - self._last_optimize >= m.optimize_every_seconds
        vacuum = m.vacuum_every_seconds is not None and now - self._last_vacuum >= m.vacuum_every_seconds
        if not (optimize or vacuum):
            return
        for state in self.tables.values():
            try:
                result = state.sink.maintain(
                    m.strategy,
                    m.target_file_size_mb,
                    state.key_columns,
                    m.vacuum_retention_hours if vacuum else None,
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
            try:
                signal.signal(sig, handler)
            except ValueError:  # not in the main thread (tests)
                pass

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


def run_maintenance(job: C.Job) -> dict[str, Any]:
    m = job.maintenance
    results = {}
    for table in job.tables:
        uri = normalize(table.path)
        sink = DeltaSink(table, uri, delta_storage_options(uri, job.s3), job.engine, job.apply.position_guard)
        # z-order needs the key columns: from primary_key in the job (else plain compaction)
        key_columns = tuple(table.primary_key)
        results[table.name] = sink.maintain(m.strategy, m.target_file_size_mb, key_columns, m.vacuum_retention_hours)
    return {"tables": results}
