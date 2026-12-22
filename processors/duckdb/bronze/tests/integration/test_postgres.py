"""PostgreSQL -> Parquet on local disk, through the real postgres_scanner extension."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tests.conftest import RunCli, assert_part_names, local_files, read_dataset, written_columns
from tests.integration.conftest import PG

SCHEMA = """
DROP SCHEMA IF EXISTS sales CASCADE;
CREATE SCHEMA sales;
CREATE TABLE sales.orders (
    id            bigint PRIMARY KEY,
    qty           smallint,
    customer_id   integer,
    amount        numeric(12, 2),
    big_amount    numeric(30, 10),
    free_numeric  numeric,
    ratio         real,
    score         double precision,
    status        text,
    code          varchar(10),
    country       char(2),
    paid          boolean,
    order_date    date,
    created_at    timestamp,
    updated_at    timestamptz,
    details       json,
    tags          jsonb,
    external_id   uuid,
    payload       bytea,
    labels        text[],
    "Mixed Case"  text
);
INSERT INTO sales.orders VALUES
 (1, 3, 42, 1234.56, 12345678901234567890.0123456789, 3.141592653589793238462643383279,
  1.5, 2.25, 'paid', 'A-1', 'BR', true, '2024-01-31', '2024-01-31 12:34:56.123456',
  '2024-01-31 12:34:56.123456+03', '{"a": 1}', '{"b": [1, 2]}',
  'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '\\xdeadbeef', '{x,y}', 'São Paulo'),
 (2, -1, 7, -0.01, 0, 1e-20, -1.5, 1e300, 'it''s "quoted"', '', 'US', false, '1970-01-01',
  '1999-12-31 23:59:59', '2000-01-01 00:00:00+00', '[]', '{}', null, '\\x', '{}', ''),
 (3, null, null, null, null, null, null, null, null, null, null, null, null, null, null,
  null, null, null, null, null, null);
CREATE TABLE sales.empty_orders (id bigint, amount numeric(10, 2), created_at timestamptz);
CREATE TABLE public.plain (id integer, name text);
INSERT INTO public.plain VALUES (1, 'one'), (2, 'two');
CREATE TABLE public.big AS
    SELECT g AS id, md5(g::text) AS h, (g % 7) AS bucket FROM generate_series(1, 200000) g;
"""


@pytest.fixture(scope="module", autouse=True)
def seeded(pg: psycopg.Connection[Any]) -> None:
    pg.execute(SCHEMA)


def test_table_types_values_and_metadata(
    run_cli: RunCli, pg_job: Any, pg_database: str, tmp_path: Path
) -> None:
    run = run_cli(pg_job(tmp_path / "orders", table="sales.orders"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 3
    files = run.result["files"]
    assert_part_names(files)
    table = pq.read_table(tmp_path / "orders" / files[0])
    assert {f.name: f.type for f in table.schema} == {
        "id": pa.int64(),
        "qty": pa.int16(),
        "customer_id": pa.int32(),
        "amount": pa.decimal128(12, 2),
        "big_amount": pa.decimal128(30, 10),
        "free_numeric": pa.string(),  # numeric without (p,s): exact text
        "ratio": pa.float32(),
        "score": pa.float64(),
        "status": pa.string(),
        "code": pa.string(),
        "country": pa.string(),
        "paid": pa.bool_(),
        "order_date": pa.date32(),
        "created_at": pa.timestamp("us"),
        "updated_at": pa.timestamp("us", tz="UTC"),
        "details": pa.string(),
        "tags": pa.string(),
        "external_id": pa.string(),
        "payload": pa.binary(),
        "labels": pa.string(),
        "Mixed Case": pa.string(),
        "_ingested_at": pa.timestamp("us", tz="UTC"),
        "_source": pa.string(),
    }
    assert run.result["columns"] == written_columns(table.schema)
    rows = {row["id"]: row for row in table.to_pylist()}
    first = rows[1]
    assert first["amount"] == Decimal("1234.56")
    assert first["big_amount"] == Decimal("12345678901234567890.0123456789")
    assert first["free_numeric"] == "3.141592653589793238462643383279"
    assert first["paid"] is True
    assert first["order_date"] == date(2024, 1, 31)
    assert first["created_at"] == datetime(2024, 1, 31, 12, 34, 56, 123456)
    assert first["updated_at"] == datetime(2024, 1, 31, 9, 34, 56, 123456, tzinfo=UTC)
    assert first["details"] == '{"a": 1}'
    assert first["tags"] == '{"b": [1, 2]}'
    assert first["external_id"] == "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    assert first["payload"] == b"\xde\xad\xbe\xef"
    assert first["labels"] == "{x,y}"
    assert first["Mixed Case"] == "São Paulo"
    assert rows[2]["status"] == 'it\'s "quoted"'
    assert rows[2]["score"] == 1e300
    assert all(v is None for k, v in rows[3].items() if not k.startswith("_") and k != "id")
    source = f"postgres://{PG.host}:{PG.port}/{pg_database}/sales.orders"
    assert {r["_source"] for r in rows.values()} == {source}
    assert len({r["_ingested_at"] for r in rows.values()}) == 1


def test_query_mode(run_cli: RunCli, pg_job: Any, pg_database: str, tmp_path: Path) -> None:
    query = "SELECT id, amount, status FROM sales.orders WHERE status = 'paid' OR id = 2 ORDER BY id;"
    run = run_cli(pg_job(tmp_path / "q", query=query))
    assert run.code == 0, run.stderr
    table = read_dataset(tmp_path / "q")
    assert table.column("id").to_pylist() == [1, 2]
    assert table.schema.field("amount").type == pa.decimal128(12, 2)
    assert run.result["columns"] == written_columns(table.schema)
    source = f"postgres://{PG.host}:{PG.port}/{pg_database}/query"
    assert set(table.column("_source").to_pylist()) == {source}


def test_table_without_schema_uses_public(run_cli: RunCli, pg_job: Any, tmp_path: Path) -> None:
    run = run_cli(pg_job(tmp_path / "p", table="plain", add_metadata_columns=False))
    assert run.code == 0, run.stderr
    assert read_dataset(tmp_path / "p").to_pylist() == [
        {"id": 1, "name": "one"},
        {"id": 2, "name": "two"},
    ]


def test_modes(run_cli: RunCli, pg_job: Any, tmp_path: Path) -> None:
    target = tmp_path / "m"
    first = run_cli(pg_job(target, table="public.plain", mode="error_if_exists"))
    assert first.code == 0, first.stderr
    assert run_cli(pg_job(target, table="public.plain", mode="error_if_exists")).code == 1
    appended = run_cli(pg_job(target, table="public.plain", mode="append"))
    assert local_files(target) == sorted(first.result["files"] + appended.result["files"])
    assert read_dataset(target).num_rows == 4
    replaced = run_cli(pg_job(target, table="public.plain", mode="overwrite"))
    assert local_files(target) == replaced.result["files"]
    assert read_dataset(target).num_rows == 2


def test_partition_by(run_cli: RunCli, pg_job: Any, tmp_path: Path) -> None:
    run = run_cli(pg_job(tmp_path / "part", table="sales.orders", partition_by=["country"]))
    assert run.code == 0, run.stderr
    dirs = sorted({f.split("/")[0] for f in run.result["files"]})
    assert dirs == ["country=BR", "country=US", "country=__HIVE_DEFAULT_PARTITION__"]
    assert read_dataset(tmp_path / "part").num_rows == 3


def test_empty_table(run_cli: RunCli, pg_job: Any, tmp_path: Path) -> None:
    run = run_cli(pg_job(tmp_path / "e", table="sales.empty_orders"))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 0
    table = pq.read_table(tmp_path / "e" / run.result["files"][0])
    assert table.num_rows == 0
    assert table.schema.field("amount").type == pa.decimal128(10, 2)
    assert table.schema.field("created_at").type == pa.timestamp("us", tz="UTC")


def test_bigger_table_streams_under_a_small_memory_limit(
    run_cli: RunCli, pg_job: Any, tmp_path: Path
) -> None:
    options = {
        "memory_limit": "128MB",
        "threads": 2,
        "row_group_size": 50000,
        "row_groups_per_file": 1,
    }
    run = run_cli(pg_job(tmp_path / "big", table="public.big", fetch_size=5000, duckdb=options))
    assert run.code == 0, run.stderr
    assert run.result["rows"] == 200000
    assert len(run.result["files"]) >= 4
    assert "fetch_size 5000 is a hint" in run.stderr
    ids = read_dataset(tmp_path / "big").column("id").to_pylist()
    assert sorted(ids) == list(range(1, 200001))


def test_wrong_password_fails_without_leaking_it(
    run_cli: RunCli, pg_job: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = pg_job(tmp_path / "x", table="public.plain")
    monkeypatch.setenv(job["source"]["password_env"], "definitely-wrong-pw")
    run = run_cli(job)
    assert run.code == 1
    assert "definitely-wrong-pw" not in run.stderr
    assert not (tmp_path / "x").exists()


def test_missing_table_fails(run_cli: RunCli, pg_job: Any, tmp_path: Path) -> None:
    run = run_cli(pg_job(tmp_path / "x", table="sales.nope"))
    assert run.code == 1
    assert "nope" in run.stderr


def test_unreachable_server_fails(run_cli: RunCli, pg_job: Any, tmp_path: Path) -> None:
    job = pg_job(tmp_path / "x", table="public.plain")
    job["source"]["port"] = 1  # nothing listens there
    assert run_cli(job).code == 1


def test_user_with_a_hard_password(
    run_cli: RunCli,
    pg: psycopg.Connection[Any],
    pg_job: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    role = f"duckdb_bronze_u_{uuid.uuid4().hex[:6]}"
    password = "p'a ss\"w\\rd;= {x}"
    escaped = password.replace("'", "''")
    pg.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{escaped}'")
    try:
        pg.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        pg.execute(f"GRANT SELECT ON public.plain TO {role}")
        job = pg_job(tmp_path / "u", table="public.plain", user=role)
        monkeypatch.setenv(job["source"]["password_env"], password)
        run = run_cli(job)
        assert run.code == 0, run.stderr
        assert read_dataset(tmp_path / "u").num_rows == 2
    finally:
        pg.execute(f"DROP OWNED BY {role}")
        pg.execute(f"DROP ROLE {role}")
