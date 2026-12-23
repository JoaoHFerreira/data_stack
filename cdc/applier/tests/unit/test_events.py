"""Event parsing and ordering per connector, on real Debezium 3.8 messages (fixtures)."""

import json
from decimal import Decimal

import pytest

from cdc_applier.events import EventError, EventParser, KafkaRecord, mysql_position, postgres_position

from conftest import parse_fixture


def test_postgres_fixture_ops_keys_and_positions():
    events = parse_fixture("postgres_messages.json", "postgres")
    customers = [e for e in events if e.topic.endswith("customers")]
    assert [e.op for e in customers] == ["r", "u", "u", "c", "u", "d", "tombstone"]
    assert customers[0].key == (1,) and customers[0].key_values == {"id": 1}
    # two updates of id=1 in ONE transaction: the LSN still orders them
    first, second = customers[1], customers[2]
    assert first.source["txId"] == second.source["txId"]
    assert first.position < second.position
    # position order == emission order for every key
    for key in {e.key for e in customers if not e.is_tombstone}:
        chain = [e for e in customers if e.key == key and not e.is_tombstone]
        assert [e.position for e in chain] == sorted(e.position for e in chain)
    delete = customers[5]
    assert delete.is_delete and delete.row["id"] == 1
    items = [e for e in events if e.topic.endswith("order_items")]
    assert items[0].key == (100, 1)


def test_mysql_fixture_ops_and_positions():
    events = parse_fixture("mysql_messages.json", "mysql")
    customers = [e for e in events if e.topic.endswith("customers")]
    assert [e.op for e in customers] == ["r", "u", "u", "c", "c", "u", "u", "d", "tombstone"]
    # multi-row INSERT: same binlog pos, different row index
    assert customers[3].source["pos"] == customers[4].source["pos"]
    assert customers[3].position < customers[4].position
    data = [e for e in customers if not e.is_tombstone]
    assert [e.position for e in data] == sorted(e.position for e in data)
    assert customers[1].source["gtid"].endswith(":26")


def test_postgres_position_is_fixed_width_and_sortable():
    small = postgres_position({"lsn": 9, "ts_ms": 5})
    big = postgres_position({"lsn": 10, "ts_ms": 1})
    assert len(small) == len(big) and small < big
    assert postgres_position({"lsn": 10, "ts_ms": 1}) < postgres_position({"lsn": 10, "ts_ms": 2})
    with pytest.raises(EventError):
        postgres_position({"ts_ms": 1})


def test_mysql_position_orders_file_then_pos_then_row():
    a = mysql_position({"file": "mysql-bin.000009", "pos": 999999, "row": 3, "ts_ms": 9})
    b = mysql_position({"file": "mysql-bin.000010", "pos": 4, "row": 0, "ts_ms": 1})
    c = mysql_position({"file": "mysql-bin.000010", "pos": 4, "row": 1, "ts_ms": 1})
    d = mysql_position({"file": "mysql-bin.1000000", "pos": 1, "row": 0, "ts_ms": 1})
    assert a < b < c < d
    with pytest.raises(EventError):
        mysql_position({"file": "weird", "pos": 1})


def test_tombstone_and_missing_key(factory):
    record = factory.record("tombstone", 7)
    event = factory.events([record])[0]
    assert event.is_tombstone and event.key == (7,) and event.position == ""
    parser = EventParser("postgres")
    good = factory.record("c", 1, {"name": "a"})
    with pytest.raises(EventError, match="without a key"):
        parser.parse(KafkaRecord("t", 0, 0, None, None, good["value"]))


def test_primary_key_override_uses_row_values(factory):
    record = factory.record("c", 1, {"name": "x"})
    event = EventParser("postgres", primary_key=("name",)).parse(
        KafkaRecord("t", 0, 0, None, record["key"], record["value"])
    )
    assert event.key == ("x",)


def test_rejects_messages_without_schema():
    parser = EventParser("postgres")
    with pytest.raises(EventError, match="schemas.enable=true"):
        parser.parse(KafkaRecord("t", 0, 0, None, b'{"id": 1}', b'{"op": "c", "after": {"id": 1}}'))


def test_schema_is_parsed_once_per_version(factory):
    parser = EventParser("postgres")
    for i in range(5):
        r = factory.record("c", i, {"name": "n"})
        parser.parse(KafkaRecord(r["topic"], 0, i, None, r["key"], r["value"]))
    assert len(parser._schemas) == 1


def test_decimals_that_come_as_json_numbers_keep_their_digits():
    """decimal.format=NUMERIC, in a row, in a delete and in the key; other numbers stay as they are."""
    decimal = {"type": "bytes", "name": "org.apache.kafka.connect.data.Decimal"}
    parameters = {"scale": "9", "connect.decimal.precision": "38"}
    fields = [
        {**decimal, "parameters": parameters, "field": "id"},
        {"type": "double", "field": "ratio"},
    ]
    struct = {"type": "struct", "fields": fields}
    digits = "12345678901234567890123456789.123456789"
    payload = f'{{"id": {digits}, "ratio": 0.1}}'
    envelope = {"type": "struct", "fields": [{**struct, "field": "before"}, {**struct, "field": "after"}]}
    key = f'{{"schema": {json.dumps(struct)}, "payload": {payload}}}'
    for op, image in (("c", "after"), ("d", "before")):
        change = f'{{"op": "{op}", "source": {{"lsn": 1}}, "{image}": {payload}}}'
        value = f'{{"schema": {json.dumps(envelope)}, "payload": {change}}}'
        event = EventParser("postgres").parse(KafkaRecord("t", 0, 0, None, key.encode(), value.encode()))
        assert event.row == event.key_values == {"id": Decimal(digits), "ratio": 0.1}
        assert event.key == (Decimal(digits), 0.1)
