"""Metrics of the continuous applier: values, exposition format and the switch in the CLI."""

import json
import socket
import time
import urllib.request

import pytest
from prometheus_client import CollectorRegistry

from cdc_applier import cli
from cdc_applier.config import load_job
from cdc_applier.metrics import Progress, ProgressCollector, serve
from cdc_applier.runner import Applier, PendingBatch

from conftest import Factory

TOPIC = "cdc.t"  # topic of conftest.Factory


def job_json(tmp_path):
    return json.dumps(
        {
            "version": 1,
            "source": {"connector": "postgres"},
            "kafka": {"bootstrap_servers": "127.0.0.1:1", "group_id": "g"},
            "tables": [{"name": "orders", "topic": TOPIC, "target": {"path": str(tmp_path / "orders")}}],
        }
    )


def values(progress):
    registry = CollectorRegistry()
    registry.register(ProgressCollector(progress))
    return lambda name: registry.get_sample_value(name, {"table": "orders"})


def now_ms(seconds_ago=0):
    return int((time.time() - seconds_ago) * 1000)


def test_lag_is_the_age_of_the_oldest_waiting_message_until_the_flush():
    progress = Progress({TOPIC: "orders"})
    value = values(progress)
    assert value("cdc_applier_lag_seconds") == 0

    progress.received(TOPIC, now_ms(seconds_ago=600))
    progress.received(TOPIC, now_ms())
    assert value("cdc_applier_lag_seconds") == pytest.approx(600, abs=5)

    progress.flushed({TOPIC: 2})
    assert value("cdc_applier_lag_seconds") == 0
    assert value("cdc_applier_messages_applied_total") == 2


def test_message_without_a_timestamp_does_not_look_fifty_years_late():
    progress = Progress({TOPIC: "orders"})
    progress.received(TOPIC, -1)
    assert values(progress)("cdc_applier_lag_seconds") == 0


def test_backlog_adds_the_partitions():
    progress = Progress({TOPIC: "orders"})
    progress.set_backlog(TOPIC, 0, 7)
    progress.set_backlog(TOPIC, 1, 5)
    progress.set_backlog(TOPIC, 1, 0)
    assert values(progress)("cdc_applier_lag_messages") == 7


class FakeMessage:
    def __init__(self, record, timestamp_ms):
        self._record, self._timestamp_ms = record, timestamp_ms

    def error(self):
        return None

    def topic(self):
        return self._record["topic"]

    def partition(self):
        return self._record["partition"]

    def offset(self):
        return self._record["offset"]

    def timestamp(self):
        return (1, self._timestamp_ms)

    def key(self):
        return self._record["key"]

    def value(self):
        return self._record["value"]


class FakeConsumer:
    high = 0

    def get_watermark_offsets(self, _partition, cached):
        assert cached, "the backlog must not ask the broker on every loop"
        return (0, self.high)

    def commit(self, offsets, asynchronous):
        pass


def test_the_consume_loop_reports_what_waits_and_what_is_applied(tmp_path):
    applier = Applier(load_job(text=job_json(tmp_path)))
    applier.consumer = FakeConsumer()
    applier.applied_offsets[(TOPIC, 0)] = 0
    value = values(applier.progress)

    applier.consumer.high = 3
    factory, batch = Factory(), PendingBatch()
    applier._accept(FakeMessage(factory.record("c", 1, {"name": "a"}, pos=1), now_ms(seconds_ago=60)), batch)
    applier._accept(FakeMessage(factory.record("c", 2, {"name": "b"}, pos=2), now_ms()), batch)
    applier._update_backlog()
    assert value("cdc_applier_lag_messages") == 3
    assert value("cdc_applier_lag_seconds") == pytest.approx(60, abs=5)

    applier._flush(batch.messages)
    applier._update_backlog()
    assert value("cdc_applier_lag_messages") == 1  # offset 2 was not read yet
    assert value("cdc_applier_lag_seconds") == 0


def test_the_backlog_of_the_start_stays_until_kafka_reports_the_topic_end(tmp_path):
    applier = Applier(load_job(text=job_json(tmp_path)))
    applier.consumer = FakeConsumer()
    applier.consumer.high = -1001
    applier.applied_offsets[(TOPIC, 0)] = 0
    applier.progress.set_backlog(TOPIC, 0, 9)
    applier._update_backlog()
    assert values(applier.progress)("cdc_applier_lag_messages") == 9


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_serve_answers_in_prometheus_format():
    port = free_port()
    serve(Progress({TOPIC: "orders"}), port)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/metrics", timeout=5) as response:
        body = response.read().decode()
    assert 'cdc_applier_lag_seconds{table="orders"} 0.0' in body


@pytest.mark.parametrize(
    ("arguments", "environment", "expected"),
    [
        ([], None, []),
        ([], "9108", [9108]),
        (["--metrics-port", "9200"], "9108", [9200]),
        (["--once"], "9108", []),
    ],
)
def test_metrics_are_served_only_in_continuous_mode_with_a_port(
    monkeypatch, tmp_path, arguments, environment, expected
):
    ports = []
    monkeypatch.setattr(cli, "serve", lambda _progress, port: ports.append(port))
    monkeypatch.setattr(Applier, "run", lambda _self: {})
    monkeypatch.delenv("CDC_APPLIER_METRICS_PORT", raising=False)
    if environment:
        monkeypatch.setenv("CDC_APPLIER_METRICS_PORT", environment)
    assert cli.main(["--job-json", job_json(tmp_path), *arguments]) == 0
    assert ports == expected
