"""Writes changes of a database into Delta tables with the sink of cdc-applier, as its job does.

    python apply_changes.py < changes.json

Runs in the environment of cdc/applier. One change of the list (`connector` is mysql and
`delete_mode` is hard when it does not say so):
{"path": "s3://...", "key": "shipment_id", "minutes_ago": 60, "op": "c", "rows": [{"shipment_id": 1, ...}]}
"""

import datetime as dt
import json
import sys
from pathlib import Path

APPLIER = Path(__file__).resolve().parents[3] / "cdc/applier"
sys.path.insert(0, str(APPLIER / "tests/unit"))

from cdc_applier.batch import prepare  # noqa: E402
from cdc_applier.config import EngineOptions, TableConfig  # noqa: E402
from cdc_applier.events import EventParser, KafkaRecord  # noqa: E402
from cdc_applier.sink import DeltaSink  # noqa: E402

from conftest import base64_of  # noqa: E402


def field(name: str, value: object, connector: str) -> dict:
    if isinstance(value, str):
        return {"field": name, "type": "string", "optional": True}
    if connector == "postgres":
        return {"field": name, "type": "int64", "optional": False}
    # BIGINT UNSIGNED, as Debezium sends it: a decimal, because it does not fit in 64 bits with a sign.
    parameters = {"scale": "0", "connect.decimal.precision": "20"}
    kind = {"type": "bytes", "name": "org.apache.kafka.connect.data.Decimal", "version": 1}
    return {"field": name, "optional": False, "parameters": parameters, **kind}


def message(change: dict, row: dict, position: int) -> KafkaRecord:
    connector = change.get("connector", "mysql")
    fields = [field(name, value, connector) for name, value in row.items()]
    as_sent = int if connector == "postgres" else base64_of
    sent = {name: value if isinstance(value, str) else as_sent(value) for name, value in row.items()}
    key = change["key"]
    deleted = change["op"] == "d"
    parts = [
        {"type": "struct", "optional": True, "fields": fields, "field": part} for part in ("before", "after")
    ]
    place = (
        {"lsn": position}
        if connector == "postgres"
        else {"file": "mysql-bin.000001", "pos": position, "row": 0}
    )
    source = {"connector": connector, "db": "d", "table": "t", **place}
    source |= {"ts_ms": 1_700_000_000_000, "snapshot": "false"}
    images = {"before": sent if deleted else None, "after": None if deleted else sent}
    body = {
        "schema": {"type": "struct", "fields": parts},
        "payload": {**images, "source": source, "op": change["op"], "ts_ms": source["ts_ms"]},
    }
    names = {"schema": {"type": "struct", "fields": [f for f in fields if f["field"] == key]}}
    name = {**names, "payload": {key: sent[key]}}
    return KafkaRecord(
        "cdc.t", 0, position, source["ts_ms"], json.dumps(name).encode(), json.dumps(body).encode()
    )


def write(change: dict) -> None:
    connector, mode = change.get("connector", "mysql"), change.get("delete_mode", "hard")
    table = TableConfig(name="t", topic="cdc.t", path=change["path"], delete_mode=mode)
    sink = DeltaSink(table, change["path"], {}, EngineOptions(), position_guard=True)
    first = (sink.applied_offset(0) or 0) + 1
    records = [message(change, row, first + index) for index, row in enumerate(change["rows"])]
    now = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=change["minutes_ago"])
    events = [EventParser(connector).parse(record) for record in records]
    sink.apply(prepare(events, connector, (change["key"],), mode, now), {0: records[-1].offset})


if __name__ == "__main__":
    for one in json.load(sys.stdin):
        write(one)
