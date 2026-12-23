"""One topic without a broker, in the place of `runner.Consumer`, for whole runs of the applier."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, OFFSET_END
from deltalake import DeltaTable

from cdc_applier.config import EngineOptions, TableConfig, load_job
from cdc_applier.runner import NO_COMMITTED_OFFSET, Applier
from cdc_applier.sink import DeltaSink

from conftest import Factory

TOPIC = "cdc.t"  # topic of conftest.Factory


class Message:
    def __init__(self, record: dict[str, Any]):
        self._record = record

    def error(self):
        return None

    def timestamp(self):
        return 1, self._record["kafka_ts_ms"]

    def __getattr__(self, name: str):
        return lambda: self._record[name]


class FakeKafka:
    """The records of a topic and what the group committed. A consumer of it is the object itself."""

    def __init__(self) -> None:
        self.records: dict[int, list[dict[str, Any]]] = {}
        self.group: dict[int, int] = {}
        self.low: dict[int, int] = {}  # retention removed what is before
        self._next: dict[int, int] = {}
        self._factories: dict[int, Factory] = {}

    def add(self, op: str, key: int, pos: int = 0, incremental: bool = False, partition: int = 0, **row):
        factory = self._factories.setdefault(partition, Factory())
        record = {**factory.record(op, key, row, pos=pos), "partition": partition}
        if incremental:
            value = record["value"].replace(b'"snapshot":"false"', b'"snapshot":"incremental"')
            record["value"] = value.replace(b'"lsn":0,', b'"lsn":null,')
        self.records.setdefault(partition, []).append(record)

    def __call__(self, _config: dict[str, Any]) -> FakeKafka:
        self._next = {}
        return self

    def list_topics(self, timeout):
        topic = SimpleNamespace(error=None, partitions=dict.fromkeys(self.records))
        return SimpleNamespace(brokers={1: "broker"}, topics={TOPIC: topic})

    def committed(self, wanted, timeout):
        def answer(partition):
            offset = self.group.get(partition, NO_COMMITTED_OFFSET)
            return SimpleNamespace(topic=TOPIC, partition=partition, offset=offset, error=None)

        return [answer(tp.partition) for tp in wanted]

    def get_watermark_offsets(self, tp, timeout=None, cached=False):
        return self.low.get(tp.partition, 0), len(self.records[tp.partition])

    def assignment(self):
        return []

    def assign(self, partitions):
        for tp in partitions:
            low, high = self.get_watermark_offsets(tp)
            special = {OFFSET_BEGINNING: low, OFFSET_END: high}
            self._next[tp.partition] = special.get(tp.offset, tp.offset)

    def consume(self, num_messages, timeout):
        messages: list[Message] = []
        for partition, start in self._next.items():
            read = self.records[partition][start:][: num_messages - len(messages)]
            self._next[partition] += len(read)
            messages.extend(map(Message, read))
        return messages

    def commit(self, offsets, asynchronous):
        self.group.update({tp.partition: tp.offset for tp in offsets})

    def close(self):
        pass


def run_once(folder: Path, reset: bool = False, **options) -> dict[str, Any]:
    """`cdc-applier --once` into ``folder``: the result of the table. ``options``: keys of the job."""
    job = {
        "version": 1,
        "source": {"connector": "postgres"},
        "kafka": {"bootstrap_servers": "unused:9092", "group_id": "g", **options.get("kafka", {})},
        "tables": [
            {"name": "t", "topic": TOPIC, "target": {"path": str(folder / "t")}, **options.get("table", {})}
        ],
        "apply": options.get("apply", {}),
    }
    result = Applier(load_job(text=json.dumps(job)), once=True, reset_offsets="earliest" if reset else None)
    return result.run()["tables"]["t"]


def table_rows(folder: Path) -> dict[int, dict[str, Any]]:
    table = DeltaTable(str(folder / "t")).to_pyarrow_dataset().to_table()
    return {row["id"]: row for row in table.to_pylist()}


def live_names(folder: Path) -> dict[int, str]:
    return {key: row["name"] for key, row in table_rows(folder).items() if not row.get("_deleted")}


def table_sink(folder: Path) -> DeltaSink:
    """What a new start of the applier finds in the table of `run_once`."""
    path = str(folder / "t")
    return DeltaSink(TableConfig("t", TOPIC, path, "hard"), path, {}, EngineOptions(), True)
