"""Prometheus metrics of the continuous applier: how far each table is behind its topic.

`Progress` is written by the consume loop and read by the HTTP thread of prometheus_client at
scrape time, so the lag keeps growing while a MERGE hangs. The reader only reads single keys or
copies of a dict, so no lock is needed.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.registry import Collector


class Progress:
    """What was read, applied and is still waiting, per topic."""

    def __init__(self, tables: dict[str, str]) -> None:
        self.tables = tables  # topic -> table name of the job
        self.applied = dict.fromkeys(tables, 0)  # messages applied since start
        self._oldest_waiting: dict[str, int] = {}  # topic -> Kafka timestamp (ms)
        self._backlog: dict[tuple[str, int], int] = {}  # (topic, partition) -> messages not applied yet

    def received(self, topic: str, timestamp_ms: int) -> None:
        """A message was read; the first one after a flush is the oldest that waits."""
        if timestamp_ms > 0:  # Kafka reports -1 for a message without a timestamp
            self._oldest_waiting.setdefault(topic, timestamp_ms)

    def flushed(self, messages_by_topic: dict[str, int]) -> None:
        """Everything received so far is in the Delta tables and its offsets are committed."""
        for topic, count in messages_by_topic.items():
            self.applied[topic] += count
        self._oldest_waiting = {}

    def set_backlog(self, topic: str, partition: int, messages: int) -> None:
        self._backlog[(topic, partition)] = messages

    def lag_seconds(self, topic: str) -> float:
        """Age of the oldest message that was read and is not applied yet; 0 when none waits."""
        oldest = self._oldest_waiting.get(topic)
        return 0.0 if oldest is None else max(0.0, time.time() - oldest / 1000)

    def lag_messages(self, topic: str) -> int:
        return sum(count for (name, _), count in self._backlog.copy().items() if name == topic)


class ProgressCollector(Collector):
    def __init__(self, progress: Progress) -> None:
        self.progress = progress

    def collect(self) -> Iterator[Metric]:
        seconds = GaugeMetricFamily(
            "cdc_applier_lag_seconds",
            "Age of the oldest change that was read from Kafka and is not in the Delta table yet.",
            labels=["table"],
        )
        messages = GaugeMetricFamily(
            "cdc_applier_lag_messages",
            "Messages of the topic that are not in the Delta table yet.",
            labels=["table"],
        )
        applied = CounterMetricFamily(
            "cdc_applier_messages_applied",
            "Messages applied since the process started.",
            labels=["table"],
        )
        for topic, table in self.progress.tables.items():
            seconds.add_metric([table], self.progress.lag_seconds(topic))
            messages.add_metric([table], self.progress.lag_messages(topic))
            applied.add_metric([table], self.progress.applied[topic])
        yield from (seconds, messages, applied)


def serve(progress: Progress, port: int) -> None:
    """Answer GET /metrics on every interface, from a daemon thread."""
    registry = CollectorRegistry()
    registry.register(ProgressCollector(progress))
    start_http_server(port, registry=registry)
