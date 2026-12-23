"""Connect schema -> Arrow mapping and value conversion."""

import datetime as dt
import json
from decimal import Decimal

import pyarrow as pa
import pytest

from cdc_applier.schema import (
    TIMESTAMP,
    column_for,
    format_time_micros,
    is_unavailable,
    row_schema_from_envelope,
)

from conftest import base64_of, decimal_b64, load_fixture


def build(field, values):
    return column_for({**field, "field": "c"}).build(values).to_pylist()


def test_decimal_precise_and_numeric():
    field = {
        "type": "bytes",
        "name": "org.apache.kafka.connect.data.Decimal",
        "parameters": {"scale": "2", "connect.decimal.precision": "12"},
    }
    assert column_for({**field, "field": "c"}).arrow_type == pa.decimal128(12, 2)
    assert build(field, ["BBo=", decimal_b64("-3.25"), None, 7]) == [
        Decimal("10.50"),
        Decimal("-3.25"),
        None,
        Decimal("7.00"),
    ]
    wide = {**field, "parameters": {"scale": "0", "connect.decimal.precision": "50"}}
    assert column_for({**wide, "field": "c"}).arrow_type == pa.string()


def test_variable_scale_decimal_is_exact_text():
    field = {"type": "struct", "name": "io.debezium.data.VariableScaleDecimal", "fields": []}
    assert build(field, [{"scale": 5, "value": "BMsv"}]) == ["3.14159"]


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize(
    ("precision", "scale"), [(38, 0), (38, 10), (38, 38), (29, 2), (65, 30), (1000, 400)]
)
def test_no_digit_of_a_decimal_is_lost(precision, scale, sign):
    unscaled = sign * int(("123456789" * (precision // 9 + 1))[:precision])
    expected = Decimal((0 if sign > 0 else 1, tuple(map(int, str(abs(unscaled)))), -scale))
    parameters = {"scale": str(scale), "connect.decimal.precision": str(precision)}
    field = {"type": "bytes", "name": "org.apache.kafka.connect.data.Decimal", "parameters": parameters}
    column = build(field, [base64_of(unscaled)])
    in_a_list = build({"type": "array", "items": field}, [[base64_of(unscaled)]])[0]
    assert [Decimal(value) for value in column + in_a_list] == [expected] * 2
    variable = {"type": "struct", "name": "io.debezium.data.VariableScaleDecimal", "fields": []}
    assert Decimal(build(variable, [{"scale": scale, "value": base64_of(unscaled)}])[0]) == expected


def test_temporal_types():
    utc = dt.UTC
    assert build({"type": "int32", "name": "io.debezium.time.Date"}, [7425]) == [dt.date(1990, 5, 1)]
    assert build({"type": "int64", "name": "io.debezium.time.MicroTimestamp"}, [1704164645654321]) == [
        dt.datetime(2024, 1, 2, 3, 4, 5, 654321, tzinfo=utc)
    ]
    assert build({"type": "int64", "name": "io.debezium.time.Timestamp"}, [1704164645654]) == [
        dt.datetime(2024, 1, 2, 3, 4, 5, 654000, tzinfo=utc)
    ]
    assert build(
        {"type": "string", "name": "io.debezium.time.ZonedTimestamp"},
        ["2024-01-02T03:04:05.123456Z", "2024-01-02T05:04:05+02:00"],
    ) == [dt.datetime(2024, 1, 2, 3, 4, 5, 123456, tzinfo=utc), dt.datetime(2024, 1, 2, 3, 4, 5, tzinfo=utc)]
    assert build({"type": "int64", "name": "io.debezium.time.MicroTime"}, [27000500000]) == [
        "07:30:00.500000"
    ]
    assert build({"type": "int32", "name": "io.debezium.time.Time"}, [1000]) == ["00:00:01.000000"]
    assert format_time_micros(86_400_000_000) == "24:00:00.000000"
    assert (
        column_for({"type": "int64", "name": "io.debezium.time.MicroTimestamp", "field": "c"}).arrow_type
        == TIMESTAMP
    )


def test_primitives_bytes_arrays_structs():
    assert build({"type": "int16"}, [7, None]) == [7, None]
    assert build({"type": "bytes"}, ["3q2+7w=="]) == [b"\xde\xad\xbe\xef"]
    assert build({"type": "array", "items": {"type": "string"}}, [["a", None]]) == [["a", None]]
    assert build({"type": "array", "items": {"type": "int32", "name": "io.debezium.time.Date"}}, [[0]]) == [
        [dt.date(1970, 1, 1)]
    ]
    assert build({"type": "struct", "fields": []}, [{"b": 1, "a": 2}]) == ['{"a":2,"b":1}']


def test_unavailable_placeholder_detection():
    assert is_unavailable("__debezium_unavailable_value")
    assert is_unavailable("X19kZWJleml1bV91bmF2YWlsYWJsZV92YWx1ZQ==")
    assert is_unavailable(["__debezium_unavailable_value"])
    assert not is_unavailable("x") and not is_unavailable(None)


def test_every_fixture_column_maps():
    for name in ("postgres_messages.json", "mysql_messages.json"):
        for message in load_fixture(name):
            if message["value"]:
                schema = row_schema_from_envelope(json.loads(message["value"])["schema"])
                assert schema.names
