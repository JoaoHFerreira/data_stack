"""Helpers for unit tests: synthetic Debezium messages (JsonConverter with schemas)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cdc_applier.events import ChangeEvent, EventParser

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


def decimal_b64(value: str) -> str:
    import base64
    from decimal import Decimal

    unscaled = int(Decimal(value).scaleb(2))
    length = max(1, (unscaled.bit_length() + 8) // 8)
    return base64.b64encode(unscaled.to_bytes(length, "big", signed=True)).decode()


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
        self,
        op: str,
        key: int,
        row: dict[str, Any] | None = None,
        pos: int = 1,
        ts: int = 1_700_000_000_000,
        partition: int = 0,
        offset: int | None = None,
    ) -> dict[str, Any]:
        if offset is None:
            offset = self.offset
            self.offset += 1
        key_bytes = json.dumps(
            {
                "schema": {"type": "struct", "fields": [self.fields[0]], "optional": False},
                "payload": {"id": key},
            }
        ).encode()
        if op == "tombstone":
            return {
                "topic": "cdc.t",
                "partition": partition,
                "offset": offset,
                "kafka_ts_ms": ts,
                "key": key_bytes,
                "value": None,
            }
        full = {"id": key, **(row or {})}
        if "balance" in full and full["balance"] is not None and not str(full["balance"]).endswith("="):
            full["balance"] = decimal_b64(str(full["balance"]))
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
            "source": self.source(pos, ts),
            "op": op,
            "ts_ms": ts + 5,
        }
        value = json.dumps({"schema": schema, "payload": payload}, separators=(",", ":")).encode()
        return {
            "topic": "cdc.t",
            "partition": partition,
            "offset": offset,
            "kafka_ts_ms": ts,
            "key": key_bytes,
            "value": value,
        }

    def events(self, records: list[dict[str, Any]]) -> list[ChangeEvent]:
        parser = EventParser(self.connector)
        return [
            parser.parse(r["topic"], r["partition"], r["offset"], r["kafka_ts_ms"], r["key"], r["value"])
            for r in records
        ]


@pytest.fixture
def factory() -> Factory:
    return Factory()


def load_fixture(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text())


def parse_fixture(name: str, connector: str) -> list[ChangeEvent]:
    parser = EventParser(connector)
    out = []
    for m in load_fixture(name):
        out.append(
            parser.parse(
                m["topic"],
                m["partition"],
                m["offset"],
                m["timestamp"],
                m["key"].encode() if m["key"] else None,
                m["value"].encode() if m["value"] is not None else None,
            )
        )
    return out
