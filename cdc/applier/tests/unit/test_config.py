"""Job validation (strict, exit 2 before any I/O)."""

import copy
from pathlib import Path

import pytest

from cdc_applier.config import InvalidJobError, load_job, parse_job

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
BASE = {
    "version": 1,
    "source": {"connector": "postgres"},
    "kafka": {"bootstrap_servers": "k:9092", "group_id": "g"},
    "tables": [
        {"name": "orders", "topic": "cdc.s.pg.public.orders", "target": {"path": "s3://lake/silver/orders"}}
    ],
}


def job(**changes):
    raw = copy.deepcopy(BASE)
    raw.update(changes)
    return raw


def test_defaults():
    parsed = parse_job(job())
    table = parsed.tables[0]
    assert table.delete_mode == "hard" and parsed.apply.position_guard is True
    assert parsed.maintenance.optimize_every_seconds == 3600 and parsed.engine.compression == "zstd"


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.yaml")), ids=lambda p: p.name)
def test_examples_are_valid(path):
    load_job(path=str(path))


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda r: r.update(extra=1), "unknown key"),
        (lambda r: r["tables"][0].update(delete_mod="soft"), "unknown key"),
        (lambda r: r["kafka"].update(properties={"enable.auto.commit": True}), "managed by the applier"),
        (lambda r: r.update(version=2), "must be 1"),
        (lambda r: r["source"].update(connector="oracle"), "must be one of"),
        (lambda r: r.update(tables=[]), "non-empty"),
        (lambda r: r["tables"].append(copy.deepcopy(r["tables"][0])), "used by another table"),
        (lambda r: r["tables"][0]["target"].update(path="gs://x/y"), "unsupported scheme"),
        (lambda r: r.update(apply={"max_batch_messages": 0}), ">= 1"),
        (lambda r: r.update(maintenance={"optimize_every": "often"}), "not a duration"),
        (lambda r: r["tables"][0].update(primary_key=["_deleted"]), "reserved"),
        (lambda r: r.update(engine_options={"cdc-applier": {"bogus": 1}}), "unknown key"),
        (lambda r: r["kafka"].update(sasl_mechanism="SCRAM-SHA-512"), "sasl_username_env"),
    ],
)
def test_invalid(mutate, message):
    raw = job()
    mutate(raw)
    with pytest.raises(InvalidJobError, match=message):
        parse_job(raw)


def test_other_engines_options_are_ignored():
    parse_job(job(engine_options={"spark": {"anything": True}, "cdc-applier": {"streamed_exec": True}}))


def test_durations_and_disable():
    parsed = parse_job(job(maintenance={"optimize_every": "1h30m", "vacuum_every": None}))
    assert (
        parsed.maintenance.optimize_every_seconds == 5400 and parsed.maintenance.vacuum_every_seconds is None
    )


def test_json_and_file_errors(tmp_path):
    with pytest.raises(InvalidJobError, match="invalid JSON"):
        load_job(text="{nope")
    with pytest.raises(InvalidJobError, match="cannot read"):
        load_job(path=str(tmp_path / "missing.yaml"))
