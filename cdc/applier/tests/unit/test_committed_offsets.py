"""Asking Kafka what the group committed: wait while the answer may still come, never guess one."""

import logging
from types import SimpleNamespace

import pytest
from confluent_kafka import KafkaError, KafkaException
from test_metrics import TOPIC, job_json

from cdc_applier import runner
from cdc_applier.config import load_job
from cdc_applier.runner import Applier

COORDINATOR = [
    KafkaError.NOT_COORDINATOR,
    KafkaError.COORDINATOR_NOT_AVAILABLE,
    KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
]


def answer(*partitions):
    """What ``committed`` returns: (group offset, error code or None) per partition."""
    return [
        SimpleNamespace(
            topic=TOPIC,
            partition=number,
            offset=offset,
            error=None if code is None else KafkaError(code),
        )
        for number, (offset, code) in enumerate(partitions)
    ]


class Broker:
    """A consumer that gives the scripted answers, the last one for every further question."""

    def __init__(self, *answers, partitions=1):
        self.answers, self.partitions = list(answers), partitions
        self.timeouts: list[float] = []
        self.assigned: list = []

    def list_topics(self, timeout):
        topic = SimpleNamespace(error=None, partitions=dict.fromkeys(range(self.partitions)))
        return SimpleNamespace(brokers={1: "broker"}, topics={TOPIC: topic})

    def committed(self, _wanted, timeout):
        self.timeouts.append(timeout)
        next_answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(next_answer, KafkaError):
            raise KafkaException(next_answer)
        return next_answer

    def get_watermark_offsets(self, _partition, timeout):
        return (0, 9)

    def assignment(self):
        return []

    def assign(self, partitions):
        self.assigned = [(tp.partition, tp.offset) for tp in partitions]


class Clock:
    """``time`` for the runner: sleeping takes no time and can send the applier a signal."""

    def __init__(self):
        self.now = 0.0
        self.on_sleep = lambda: None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep()


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(runner, "time", fake)
    return fake


def applier_for(tmp_path, broker, auto_offset_reset="latest"):
    job = job_json(tmp_path).replace('"group_id"', f'"auto_offset_reset": "{auto_offset_reset}", "group_id"')
    applier = Applier(load_job(text=job))
    applier.consumer = broker
    return applier


def failure(applier) -> int:
    with pytest.raises(KafkaException) as raised:
        applier._assign()
    return raised.value.args[0].code()


@pytest.mark.parametrize("code", COORDINATOR)
def test_a_coordinator_that_is_not_ready_is_asked_again(tmp_path, clock, caplog, code):
    broker = Broker(KafkaError(code), KafkaError(code), answer((4, None)))
    with caplog.at_level(logging.WARNING):
        applier_for(tmp_path, broker)._assign()
    assert broker.assigned == [(0, 4)] and len(broker.timeouts) == 3
    assert "asking again" in caplog.text


def test_an_error_the_client_marks_as_retriable_is_asked_again(tmp_path, clock):
    broker = Broker(KafkaError(KafkaError._TIMED_OUT, retriable=True), answer((4, None)))
    applier_for(tmp_path, broker)._assign()
    assert broker.assigned == [(0, 4)]


def test_a_partition_error_that_passes_is_not_read_as_no_offset(tmp_path, clock):
    broker = Broker(
        answer((4, None), (-1001, KafkaError.NOT_COORDINATOR)), answer((4, None), (7, None)), partitions=2
    )
    applier_for(tmp_path, broker)._assign()
    assert broker.assigned == [(0, 4), (1, 7)]  # without the wait, partition 1 would start at the end


@pytest.mark.parametrize("code", [KafkaError.TOPIC_AUTHORIZATION_FAILED, KafkaError.UNKNOWN_TOPIC_OR_PART])
def test_a_partition_error_that_stays_fails_at_once(tmp_path, clock, code):
    broker = Broker(answer((-1001, KafkaError.NOT_COORDINATOR), (-1001, code)), partitions=2)
    assert failure(applier_for(tmp_path, broker)) == code
    assert broker.assigned == [] and len(broker.timeouts) == 1 and clock.now == 0


def test_a_refused_question_fails_at_once(tmp_path, clock):
    broker = Broker(KafkaError(KafkaError.GROUP_AUTHORIZATION_FAILED))
    assert failure(applier_for(tmp_path, broker)) == KafkaError.GROUP_AUTHORIZATION_FAILED
    assert len(broker.timeouts) == 1 and clock.now == 0


def test_the_wait_ends_with_the_error_of_kafka(tmp_path, clock):
    broker = Broker(KafkaError(KafkaError.NOT_COORDINATOR))
    assert failure(applier_for(tmp_path, broker)) == KafkaError.NOT_COORDINATOR
    assert len(broker.timeouts) > 1
    assert clock.now <= runner.COMMITTED_WAIT_SECONDS
    assert max(broker.timeouts) <= runner.KAFKA_TIMEOUT_SECONDS


def test_a_stop_signal_ends_the_wait(tmp_path, clock):
    broker = Broker(KafkaError(KafkaError.NOT_COORDINATOR))
    applier = applier_for(tmp_path, broker)
    signalled: list[float] = []

    def stop():
        if clock.now >= 2 and not applier.stop_requested:
            applier.stop_requested = True
            signalled.append(clock.now)

    clock.on_sleep = stop
    assert failure(applier) == KafkaError.NOT_COORDINATOR
    assert clock.now - signalled[0] <= runner.POLL_SECONDS
