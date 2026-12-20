"""MySQL -> Parquet on local disk, through the real mysql_scanner extension."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pymysql
import pytest

from tests.conftest import RunCli, assert_part_names, local_files, read_dataset
from tests.integration.conftest import MYSQL

STATEMENTS = [
    "DROP TABLE IF EXISTS orders",
    "DROP TABLE IF EXISTS empty_orders",
    """
    CREATE TABLE orders (
        id            bigint PRIMARY KEY,
        qty           smallint,
        tiny          tinyint,
        flag          tinyint(1),
        is_paid       boolean,
        mid           mediumint,
        customer_id   int,
        big_unsigned  bigint unsigned,
        amount        decimal(12, 2),
        wide          decimal(50, 10),
        ratio         float,
        score         double,
        status        varchar(20),
        note          text,
        country       char(2),
        order_date    date,
        created_at    datetime(6),
        updated_at    timestamp(6) NULL,
        details       json,
        payload       blob,
        kind          enum('retail', 'wholesale'),
        opts          set('x', 'y'),
        t             time,
        yr            year,
        b8            bit(8),
        `Mixed Case`  varchar(20)
    )
    """,
    # TIMESTAMP is stored in UTC and converted from the session zone on insert
    "SET time_zone = '+03:00'",
    """
    INSERT INTO orders VALUES
     (1, 3, -5, 2, 1, 70000, 42, 18446744073709551615, 1234.56,
      1234567890123456789012345678901234567890.0123456789, 1.5, 2.25, 'paid', 'long text',
      'BR', '2024-01-31', '2024-01-31 12:34:56.123456', '2024-01-31 12:34:56.123456',
      '{"a": 1}', x'deadbeef', 'retail', 'x,y', '838:59:59', 2024, b'10101010', 'São Paulo'),
     (2, -1, 0, 0, 0, 0, 7, 0, -0.01, 0, -1.5, 1e300, 'it''s "quoted"', '', 'US',
      '1970-01-01', '1999-12-31 23:59:59', '2000-01-01 03:00:00', '[]', x'', 'wholesale', '',
      '00:00:00', 1999, b'0', ''),
     (3, null, null, null, null, null, null, null, null, null, null, null, null, null, null,
      null, null, null, null, null, null, null, null, null, null, null)
    """,
    "SET time_zone = '+00:00'",
    "CREATE TABLE empty_orders (id bigint, amount decimal(10, 2), created_at datetime)",
]


@pytest.fixture(scope="module", autouse=True)
def seeded(mysql: pymysql.connections.Connection[Any]) -> None:
    with mysql.cursor() as cur:
        for statement in STATEMENTS:
            cur.execute(statement)


def test_table_types_values_and_metadata(
    run_cli: RunCli, mysql_job: Any, mysql_database: str, tmp_path: Path
) -> None:
    run = run_cli(mysql_job(tmp_path / "orders", table="orders"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 3
    assert_part_names(run.result["files"])
    table = pq.read_table(tmp_path / "orders" / run.result["files"][0])
    assert {f.name: f.type for f in table.schema} == {
        "id": pa.int64(),
        "qty": pa.int16(),
        "tiny": pa.int8(),
        "flag": pa.int8(),  # TINYINT(1) stays an integer by default (lossless)
        "is_paid": pa.int8(),  # BOOLEAN is TINYINT(1) in MySQL
        "mid": pa.int32(),
        "customer_id": pa.int32(),
        "big_unsigned": pa.uint64(),
        "amount": pa.decimal128(12, 2),
        "wide": pa.string(),  # DECIMAL(50,10) does not fit decimal128: exact text
        "ratio": pa.float32(),
        "score": pa.float64(),
        "status": pa.string(),
        "note": pa.string(),
        "country": pa.string(),
        "order_date": pa.date32(),
        "created_at": pa.timestamp("us"),  # DATETIME has no zone
        "updated_at": pa.timestamp("us", tz="UTC"),  # TIMESTAMP is an instant
        "details": pa.string(),
        "payload": pa.binary(),
        "kind": pa.string(),
        "opts": pa.string(),
        "t": pa.string(),
        "yr": pa.int32(),
        "b8": pa.binary(),
        "Mixed Case": pa.string(),
        "_ingested_at": pa.timestamp("us", tz="UTC"),
        "_source": pa.string(),
    }
    rows = {row["id"]: row for row in table.to_pylist()}
    first = rows[1]
    assert first["flag"] == 2  # would be True (and lose the value) as a boolean
    assert first["big_unsigned"] == 18446744073709551615
    assert first["amount"] == Decimal("1234.56")
    assert first["wide"] == "1234567890123456789012345678901234567890.0123456789"
    assert first["order_date"] == date(2024, 1, 31)
    assert first["created_at"] == datetime(2024, 1, 31, 12, 34, 56, 123456)
    assert first["updated_at"] == datetime(2024, 1, 31, 9, 34, 56, 123456, tzinfo=UTC)
    assert first["details"] == '{"a": 1}'
    assert first["payload"] == b"\xde\xad\xbe\xef"
    assert (first["kind"], first["opts"], first["t"], first["yr"]) == (
        "retail",
        "x,y",
        "838:59:59",
        2024,
    )
    assert first["b8"] == b"\xaa"
    assert first["Mixed Case"] == "São Paulo"
    assert rows[2]["updated_at"] == datetime(2000, 1, 1, 0, 0, tzinfo=UTC)
    assert rows[2]["status"] == 'it\'s "quoted"'
    assert all(v is None for k, v in rows[3].items() if not k.startswith("_") and k != "id")
    source = f"mysql://{MYSQL.host}:{MYSQL.port}/{mysql_database}/orders"
    assert {r["_source"] for r in rows.values()} == {source}


def test_tinyint1_as_boolean_option(run_cli: RunCli, mysql_job: Any, tmp_path: Path) -> None:
    job = mysql_job(tmp_path / "b", table="orders", duckdb={"mysql_tinyint1_as_boolean": True})
    run = run_cli(job)
    assert run.code == 0, run.stderr
    table = read_dataset(tmp_path / "b")
    assert table.schema.field("flag").type == pa.bool_()
    assert table.schema.field("tiny").type == pa.int8()


def test_query_mode(run_cli: RunCli, mysql_job: Any, mysql_database: str, tmp_path: Path) -> None:
    query = "SELECT id, amount, updated_at FROM orders WHERE status = 'paid' OR id = 2 ORDER BY id;"
    run = run_cli(mysql_job(tmp_path / "q", query=query))
    assert run.code == 0, run.stderr
    table = read_dataset(tmp_path / "q")
    assert table.column("id").to_pylist() == [1, 2]
    # in query mode TIMESTAMP columns are UTC values without a zone annotation
    assert table.column("updated_at").to_pylist()[0] == datetime(2024, 1, 31, 9, 34, 56, 123456)
    source = f"mysql://{MYSQL.host}:{MYSQL.port}/{mysql_database}/query"
    assert set(table.column("_source").to_pylist()) == {source}


def test_schema_qualified_table(
    run_cli: RunCli, mysql_job: Any, mysql_database: str, tmp_path: Path
) -> None:
    run = run_cli(mysql_job(tmp_path / "s", table=f"{mysql_database}.orders"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 3


def test_modes_and_partitions(run_cli: RunCli, mysql_job: Any, tmp_path: Path) -> None:
    target = tmp_path / "m"
    first = run_cli(mysql_job(target, table="orders", partition_by=["country"]))
    assert first.code == 0, first.stderr
    assert {f.split("/")[0] for f in first.result["files"]} == {
        "country=BR",
        "country=US",
        "country=__HIVE_DEFAULT_PARTITION__",
    }
    appended = run_cli(mysql_job(target, table="orders", partition_by=["country"], mode="append"))
    assert local_files(target) == sorted(first.result["files"] + appended.result["files"])
    assert read_dataset(target).num_rows == 6
    assert run_cli(mysql_job(target, table="orders", mode="error_if_exists")).code == 1
    replaced = run_cli(mysql_job(target, table="orders"))
    assert local_files(target) == replaced.result["files"]


def test_empty_table(run_cli: RunCli, mysql_job: Any, tmp_path: Path) -> None:
    run = run_cli(mysql_job(tmp_path / "e", table="empty_orders"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 0
    table = pq.read_table(tmp_path / "e" / run.result["files"][0])
    assert table.num_rows == 0
    assert table.schema.field("amount").type == pa.decimal128(10, 2)


def test_missing_table_fails(run_cli: RunCli, mysql_job: Any, tmp_path: Path) -> None:
    run = run_cli(mysql_job(tmp_path / "x", table="nope"))
    assert run.code == 1
    assert "not found" in run.stderr


def test_wrong_password_fails_without_leaking_it(
    run_cli: RunCli, mysql_job: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = mysql_job(tmp_path / "x", table="orders")
    monkeypatch.setenv(job["source"]["password_env"], "definitely-wrong-pw")
    run = run_cli(job)
    assert run.code == 1
    assert "definitely-wrong-pw" not in run.stderr


def test_user_with_a_hard_password(
    run_cli: RunCli,
    mysql: pymysql.connections.Connection[Any],
    mysql_job: Any,
    mysql_database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = f"duckdb_bronze_u_{uuid.uuid4().hex[:6]}"
    password = "p'a ss\"w\\rd;= {x}"
    with mysql.cursor() as cur:
        cur.execute(f"CREATE USER '{user}'@'%%' IDENTIFIED BY %s", (password,))
        try:
            cur.execute(f"GRANT SELECT ON `{mysql_database}`.* TO '{user}'@'%'")
            job = mysql_job(tmp_path / "u", table="orders", user=user)
            monkeypatch.setenv(job["source"]["password_env"], password)
            run = run_cli(job)
            assert run.code == 0, run.stderr
            assert read_dataset(tmp_path / "u").num_rows == 3
        finally:
            cur.execute(f"DROP USER '{user}'@'%'")
