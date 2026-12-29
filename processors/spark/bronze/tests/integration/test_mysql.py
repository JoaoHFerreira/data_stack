"""MySQL -> local Parquet and S3, through the real CLI."""

from __future__ import annotations

import datetime as dt
import decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from spark_bronze_it import S3, Database, read_dataset, schema_of


@pytest.fixture(scope="module")
def mysql_tables(mysql: Database) -> Database:
    mysql.execute(
        """CREATE TABLE all_types (
            id int PRIMARY KEY AUTO_INCREMENT, c_tinyint tinyint, c_tinyint1 tinyint(1),
            c_smallint smallint, c_mediumint mediumint, c_int int, c_int_u int unsigned, c_bigint bigint,
            c_bigint_u bigint unsigned,
            c_float float, c_double double, c_dec decimal(12,3), c_dec_big decimal(65,10), c_char char(5),
            c_varchar varchar(20), c_text text, c_json json, c_date date, c_datetime datetime(6),
            c_timestamp timestamp(6) NULL, c_time time(6), c_year year, c_bit1 bit(1), c_bit8 bit(8),
            c_enum enum('a','b'), c_set set('x','y'), c_blob blob, c_zero_date datetime NULL)""",
        """INSERT INTO all_types VALUES (NULL, -128, 1, -32768, 8388607, 2147483647, 4294967295,
            9223372036854775807, 18446744073709551615, 1.5, 2.25, 123456789.123,
            12345678901234567890123456789.0123456789, 'ab', 'héllo ✓', 'txt', '{"a": 1}', '2024-02-29',
            '2024-03-10 02:30:00.123456', '2024-01-01 12:00:00.654321', '-838:59:59.000000', 2024,
            b'1', b'101',
            'b', 'x,y', x'deadbeef', '0000-00-00 00:00:00')""",
        "INSERT INTO all_types (c_int) VALUES (NULL)",
        """CREATE TABLE events (id bigint PRIMARY KEY, country char(2), created_at datetime)""",
        """INSERT INTO events
            WITH RECURSIVE g(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM g WHERE n < 600)
            SELECT n, ELT(1 + n % 3, 'BR', 'AR', 'CL'), TIMESTAMP('2024-01-01') + INTERVAL n HOUR FROM g""",
    )
    return mysql


def test_all_types_to_local(mysql_tables: Database, cli, lake: Path):
    target = lake / "mysql_all"
    # The session time zone is forced to UTC, so the TIMESTAMP literal above (inserted in the
    # server's UTC session) reads back unchanged as an instant.
    result = cli({"source": mysql_tables.source(table="all_types"), "target": {"path": str(target)}}).payload
    assert result["rows"] == 2

    schema = schema_of(target)
    expected = {
        "c_tinyint": pa.int8(),
        "c_tinyint1": pa.bool_(),
        "c_smallint": pa.int16(),
        "c_mediumint": pa.int32(),
        "c_int": pa.int32(),
        "c_int_u": pa.int64(),
        "c_bigint": pa.int64(),
        "c_bigint_u": pa.decimal128(20, 0),
        "c_float": pa.float32(),
        "c_double": pa.float64(),
        "c_dec": pa.decimal128(12, 3),
        "c_dec_big": pa.string(),
        "c_char": pa.string(),
        "c_json": pa.string(),
        "c_date": pa.date32(),
        "c_datetime": pa.timestamp("us"),
        "c_timestamp": pa.timestamp("us", tz="UTC"),
        "c_time": pa.string(),
        "c_year": pa.int16(),
        "c_bit1": pa.bool_(),
        "c_bit8": pa.int64(),
        "c_enum": pa.string(),
        "c_set": pa.string(),
        "c_blob": pa.binary(),
        "c_zero_date": pa.timestamp("us"),
    }
    assert {name: schema.field(name).type for name in expected} == expected

    rows = {row["id"]: row for row in pq.read_table(target).to_pylist()}
    full = rows[1]
    assert full["c_tinyint1"] is True
    assert full["c_int_u"] == 4294967295
    assert full["c_bigint_u"] == decimal.Decimal("18446744073709551615")
    assert full["c_dec_big"] == "12345678901234567890123456789.0123456789"
    assert full["c_char"] == "ab"  # MySQL strips CHAR padding; Spark adds none
    assert full["c_varchar"] == "héllo ✓"
    assert full["c_datetime"] == dt.datetime(2024, 3, 10, 2, 30, 0, 123456)
    assert full["c_timestamp"] == dt.datetime(2024, 1, 1, 12, 0, 0, 654321, tzinfo=dt.UTC)
    assert full["c_time"] == "-838:59:59"  # TIME can exceed 24h: kept as text
    assert full["c_year"] == 2024
    assert full["c_bit8"] == 5
    assert full["c_set"] == "x,y"
    assert full["c_zero_date"] is None  # zeroDateTimeBehavior=CONVERT_TO_NULL
    assert rows[2]["c_int"] is None
    assert full["_source"] == (
        f"mysql://{mysql_tables.service.host}:{mysql_tables.service.port}/{mysql_tables.name}/all_types"
    )


def test_tinyint1_as_int8(mysql_tables: Database, cli, lake: Path):
    target = lake / "mysql_tinyint"
    job = {
        "source": mysql_tables.source(query="SELECT id, c_tinyint1 FROM all_types"),
        "target": {"path": str(target)},
        "engine_options": {"spark": {"tinyint1_as_boolean": False}},
    }
    cli(job)
    assert schema_of(target).field("c_tinyint1").type == pa.int8()
    assert sorted(read_dataset(target).column("c_tinyint1").to_pylist(), key=str) == [1, None]


@pytest.mark.parametrize(
    "read", [{"table": "events"}, {"query": "SELECT * FROM events"}], ids=["table", "query"]
)
def test_parallel_read_on_datetime_to_s3(
    mysql_tables: Database, s3: S3, cli, tmp_path: Path, read: dict[str, str]
):
    prefix = f"bronze/mysql/events_{next(iter(read))}"
    job = {
        "source": mysql_tables.source(**read, fetch_size=50),
        "target": s3.target(prefix, partition_by=["country"]),
        "engine_options": {"spark": {"partition_column": "created_at", "num_partitions": 3}},
    }
    result = cli(job)
    assert "computed bounds of created_at" in result.stderr
    payload = result.payload
    assert payload["target"] == f"s3://{s3.bucket}/{prefix}"
    data_keys = [key for key in s3.keys(prefix) if key.endswith(".parquet")]
    assert data_keys == payload["files"]
    assert all(key.split("/")[0] in ("country=AR", "country=BR", "country=CL") for key in data_keys)
    assert not [key for key in s3.keys(prefix) if "_tmp-spark-bronze-" in key]
    table = s3.read_table(prefix, tmp_path)
    assert sorted(table.column("id").to_pylist()) == list(range(1, 601))
