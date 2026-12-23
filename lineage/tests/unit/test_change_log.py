"""Keys of messages, as the converter of Kafka Connect writes them."""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from typing import Any

import pytest

from stack_lineage.change_log import _parse_key

DECIMAL = "org.apache.kafka.connect.data.Decimal"
# More digits than the 28 that Python calculates with.
WIDE = 12345678901234567890123456789012345678


def message_key(value: str, scale: int) -> str:
    """``value``: the JSON text of the value."""
    field = {"field": "id", "type": "bytes", "name": DECIMAL, "parameters": {"scale": str(scale)}}
    schema = json.dumps({"type": "struct", "fields": [field]})
    return f'{{"schema": {schema}, "payload": {{"id": {value}}}}}'


def as_bytes(unscaled: int) -> str:
    return json.dumps(base64.b64encode(unscaled.to_bytes(17, "big", signed=True)).decode())


@pytest.mark.parametrize(
    ("value", "scale", "expected"),
    [
        (as_bytes(WIDE), 0, str(WIDE)),
        (as_bytes(-WIDE), 4, "-1234567890123456789012345678901234.5678"),
        # decimal.format=NUMERIC: a JSON number
        (str(WIDE), 0, str(WIDE)),
        ("1234567890123456.25", 2, "1234567890123456.25"),
        ("-0.12345678901234567890123456789012", 32, "-0.12345678901234567890123456789012"),
    ],
)
def test_a_decimal_key_keeps_every_digit(value: str, scale: int, expected: str) -> None:
    ((name, decoded),) = _parse_key(message_key(value, scale))
    assert (name, str(decoded)) == ("id", expected)


def test_a_key_of_a_float_column_stays_a_float() -> None:
    """A Decimal would not be equal to the value of the table."""
    schema: dict[str, Any] = {"type": "struct", "fields": [{"field": "id", "type": "double"}]}
    ((_, decoded),) = _parse_key(json.dumps({"schema": schema, "payload": {"id": 0.5}}))
    assert type(decoded) is float and decoded != Decimal("0.5000000000000001")
