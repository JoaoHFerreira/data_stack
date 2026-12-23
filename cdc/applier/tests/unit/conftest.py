"""Helpers for unit tests: synthetic Debezium messages (JsonConverter with schemas)."""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cdc_applier.events import ChangeEvent, EventParser, KafkaRecord

FIXTURES = Path(__file__).parent / "fixtures"

FIELDS = [
    {"type": "int32", "optional": False, "field": "id"},
    {"type": "string", "optional": True, "field": "name"},
    {
        "type": "bytes",
        "optional": True,
        "name": "org.apache.kafka.connect.data.Decimal",
        "version": 1,
        "parameters": {"scale": "2", "connect.decimal.precision": "12"},
        "field": "balance",
    },
    {"type": "string", "optional": True, "field": "note"},
]


def base64_of(unscaled: int) -> str:
    """As Connect writes a decimal without its scale."""
    length = max(1, (unscaled.bit_length() + 8) // 8)
    return base64.b64encode(unscaled.to_bytes(length, "big", signed=True)).decode()


def decimal_b64(value: str) -> str:
    return base64_of(int(Decimal(value).scaleb(2)))


class Factory:
    """Builds raw (key, value) Kafka records like Debezium would for table public.t."""

    def __init__(self, connector: str = "postgres", fields: list[dict[str, Any]] | None = None):
        self.connector = connector
        self.fields = fields or FIELDS
        self.offset = 0

    def source(self, pos: int, ts: int) -> dict[str, Any]:
        if self.connector == "postgres":
            return {
                "connector": "postgresql",
                "name": "cdc.t.pg",
                "db": "app",
                "schema": "public",
                "table": "t",
                "lsn": pos,
                "ts_ms": ts,
                "snapshot": "false",
            }
        return {
            "connector": "mysql",
            "name": "cdc.t.my",
            "db": "app",
            "table": "t",
            "file": "mysql-bin.000007",
            "pos": pos,
            "row": 0,
            "ts_ms": ts,
            "gtid": "uuid:1",
            "snapshot": "false",
        }

    def record(
        self, op: str, key: int, row: dict[str, Any] | None = None, pos: int = 1, ts: int = 1_700_000_000_000
    ) -> dict[str, Any]:
        """Next record of partition 0; set ``self.offset`` first to place it at a given offset."""
        offset = self.offset
        self.offset += 1
        value = None if op == "tombstone" else self._value(op, key, row, self.source(pos, ts))
        return {
            "topic": "cdc.t",
            "partition": 0,
            "offset": offset,
            "kafka_ts_ms": ts,
            "key": self._key(key),
            "value": value,
        }

    def _key(self, key: int) -> bytes:
        key_schema = {"type": "struct", "fields": [self.fields[0]], "optional": False}
        return json.dumps({"schema": key_schema, "payload": {"id": key}}).encode()

    def _value(self, op: str, key: int, row: dict[str, Any] | None, source: dict[str, Any]) -> bytes:
        full = {"id": key, **(row or {})}
        balance = full.get("balance")
        if balance is not None and not str(balance).endswith("="):
            full["balance"] = decimal_b64(str(balance))
        row_schema = {"type": "struct", "fields": self.fields, "optional": True, "name": "cdc.t.Value"}
        schema = {
            "type": "struct",
            "name": "cdc.t.Envelope",
            "fields": [
                {**row_schema, "field": "before"},
                {**row_schema, "field": "after"},
                {"type": "struct", "fields": [], "optional": False, "field": "source"},
                {"type": "string", "optional": False, "field": "op"},
            ],
        }
        payload = {
            "before": full if op == "d" else None,
            "after": None if op == "d" else full,
            "source": source,
            "op": op,
            "ts_ms": source["ts_ms"] + 5,
        }
        return json.dumps({"schema": schema, "payload": payload}, separators=(",", ":")).encode()

    def events(self, records: list[dict[str, Any]]) -> list[ChangeEvent]:
        parser = EventParser(self.connector)
        return [parser.parse(KafkaRecord(**r)) for r in records]


@pytest.fixture
def factory() -> Factory:
    return Factory()


def load_fixture(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text())


def parse_fixture(name: str, connector: str) -> list[ChangeEvent]:
    parser = EventParser(connector)
    return [parser.parse(_fixture_record(m)) for m in load_fixture(name)]


def _fixture_record(message: dict[str, Any]) -> KafkaRecord:
    key = message["key"].encode() if message["key"] else None
    value = message["value"].encode() if message["value"] is not None else None
    return KafkaRecord(
        message["topic"], message["partition"], message["offset"], message["timestamp"], key, value
    )
