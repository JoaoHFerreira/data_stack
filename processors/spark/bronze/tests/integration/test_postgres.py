"""PostgreSQL -> local Parquet, through the real CLI (one Spark JVM per run)."""

from __future__ import annotations

import datetime as dt
import decimal
import re
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from spark_bronze_it import (
    Database,
    all_entries,
    data_files,
    read_dataset,
    run_cli,
    schema_of,
    written_columns,
)

UTC = dt.UTC
FILE_RE = r"part-\d{5}-{run}\.parquet"


@pytest.fixture(scope="module")
def pg_tables(pg: Database) -> Database:
    pg.execute(
        "CREATE SCHEMA sales",
        "CREATE TYPE sales.mood AS ENUM ('sad', 'happy')",
        """CREATE TABLE sales.all_types (
            id serial PRIMARY KEY, c_smallint smallint, c_int int, c_bigint bigint, c_real real,
            c_double double precision, c_numeric numeric(12,3), c_numeric_wide numeric(50,10),
            c_numeric_free numeric,
            c_bool boolean, c_text text, c_varchar varchar(10), c_char char(5), c_date date, c_ts timestamp,
            c_tstz timestamptz, c_time time, c_json json, c_jsonb jsonb, c_uuid uuid, c_bytea bytea,
            c_int_arr int[], c_mood sales.mood)""",
        """INSERT INTO sales.all_types (c_smallint, c_int, c_bigint, c_real, c_double, c_numeric,
            c_numeric_wide, c_numeric_free, c_bool, c_text, c_varchar, c_char, c_date, c_ts, c_tstz, c_time,
            c_json, c_jsonb, c_uuid, c_bytea, c_int_arr, c_mood) VALUES
            (-32768, 2147483647, 9223372036854775807, 1.5, 2.25, 123456789.123,
             12345678901234567890123456789.0123456789, 1.5, true, 'héllo ✓', 'abc', 'ab', '2024-02-29',
             '2024-03-10 02:30:00.123456', '2024-01-01 12:00:00.654321+03', '13:14:15.5', '{"a": 1}',
             '{"b": [1, 2]}',
             'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '\\xdeadbeef', '{1,2,3}', 'happy')""",
        "INSERT INTO sales.all_types (c_int) VALUES (NULL)",
        "INSERT INTO sales.all_types (c_text, c_bool) VALUES ('line1\nline2, \"quoted\"', false)",
        """CREATE TABLE sales.events AS
            SELECT g AS id, (ARRAY['BR','AR','CL','UY'])[1 + g % 4] AS country,
                   (g % 100 + 0.25)::numeric(10,2) AS amount,
                   timestamptz '2024-01-01 00:00:00+00' + g * interval '1 hour' AS created_at
            FROM generate_series(1, 1000) AS g""",
        "CREATE TABLE sales.empty_t (id bigint, country text, amount numeric(10,2))",
    )
    return pg


def test_all_types_to_local_with_metadata(pg_tables: Database, cli, lake: Path):
    target = lake / "all_types"
    result = cli({"source": pg_tables.source(table="sales.all_types"), "target": {"path": str(target)}})

    payload = result.payload
    run_id = payload["run_id"]
    assert payload["status"] == "ok" and payload["engine"] == "spark" and payload["layer"] == "bronze"
    assert payload["rows"] == 3
    assert payload["target"] == str(target)
    assert payload["files"] == [f"part-00000-{run_id}.parquet"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", payload["started_at"])
    assert all_entries(target) == payload["files"]  # no staging, no _SUCCESS, no .crc left behind

    schema = schema_of(target)
    expected = {
        "id": pa.int32(),
        "c_smallint": pa.int16(),
        "c_int": pa.int32(),
        "c_bigint": pa.int64(),
        "c_real": pa.float32(),
        "c_double": pa.float64(),
        "c_numeric": pa.decimal128(12, 3),
        "c_numeric_wide": pa.string(),
        "c_numeric_free": pa.decimal128(38, 18),
        "c_bool": pa.bool_(),
        "c_text": pa.string(),
        "c_char": pa.string(),
        "c_date": pa.date32(),
        "c_ts": pa.timestamp("us"),
        "c_tstz": pa.timestamp("us", tz="UTC"),
        "c_time": pa.string(),
        "c_json": pa.string(),
        "c_jsonb": pa.string(),
        "c_uuid": pa.string(),
        "c_bytea": pa.binary(),
        "c_int_arr": pa.list_(pa.int32()),
        "c_mood": pa.string(),
        "_ingested_at": pa.timestamp("us", tz="UTC"),
        "_source": pa.string(),
    }
    assert {name: schema.field(name).type for name in expected} == expected
    assert payload["columns"] == written_columns(schema)

    rows = {row["id"]: row for row in pq.read_table(target).to_pylist()}
    full = rows[1]
    assert full["c_smallint"] == -32768 and full["c_bigint"] == 9223372036854775807
    assert full["c_numeric"] == decimal.Decimal("123456789.123")
    assert full["c_numeric_wide"] == "12345678901234567890123456789.0123456789"
    assert full["c_text"] == "héllo ✓"
    assert full["c_char"] == "ab   "  # PostgreSQL pads char(n) itself
    assert full["c_date"] == dt.date(2024, 2, 29)
    assert full["c_ts"] == dt.datetime(2024, 3, 10, 2, 30, 0, 123456)  # wall clock kept (a DST gap elsewhere)
    assert full["c_tstz"] == dt.datetime(
        2024, 1, 1, 9, 0, 0, 654321, tzinfo=UTC
    )  # database default is not UTC
    assert full["c_time"] == "13:14:15.5"
    assert full["c_jsonb"] == '{"b": [1, 2]}'
    assert full["c_bytea"] == b"\xde\xad\xbe\xef"
    assert full["c_int_arr"] == [1, 2, 3]
    assert all(
        value is None for key, value in rows[2].items() if key not in ("id", "_ingested_at", "_source")
    )
    assert rows[3]["c_text"] == 'line1\nline2, "quoted"'

    ingested = {row["_ingested_at"] for row in rows.values()}
    assert len(ingested) == 1
    started = dt.datetime.fromisoformat(payload["started_at"].replace("Z", "+00:00"))
    assert started <= ingested.pop() < started + dt.timedelta(seconds=1)
    host, port = pg_tables.service.host, pg_tables.service.port
    assert {row["_source"] for row in rows.values()} == {
        f"postgres://{host}:{port}/{pg_tables.name}/sales.all_types"
    }


def test_query_without_metadata_and_small_fetch_size(pg_tables: Database, cli, lake: Path):
    target = lake / "big_amounts"
    query = "SELECT id, country, amount FROM sales.events WHERE amount > 50 ORDER BY id;"
    source = pg_tables.source(query=query, fetch_size=7)
    result = cli({"source": source, "target": {"path": f"file://{target}", "add_metadata_columns": False}})
    expected = pg_tables.execute("SELECT count(*) FROM sales.events WHERE amount > 50")[0][0]
    table = read_dataset(target)
    assert result.payload["rows"] == expected == table.num_rows
    assert table.column_names == ["id", "country", "amount"]
    assert result.payload["columns"] == written_columns(schema_of(target))
    assert result.payload["ingested_at"] is None


def test_query_source_column(pg_tables: Database, cli, lake: Path):
    target = lake / "q"
    cli({"source": pg_tables.source(query="SELECT 1 AS one"), "target": {"path": str(target)}})
    (row,) = read_dataset(target).to_pylist()
    assert row["_source"].endswith(f"/{pg_tables.name}/query")


def test_overwrite_append_and_error_if_exists(pg_tables: Database, cli, lake: Path):
    target = lake / "events"
    job = {"source": pg_tables.source(table="sales.events"), "target": {"path": str(target)}}

    first = cli(job).payload
    second = cli(job).payload
    assert data_files(target) == second["files"] != first["files"]  # the first run's files are gone
    assert read_dataset(target).num_rows == 1000

    appended = cli({**job, "target": {"path": str(target), "mode": "append"}}).payload
    assert data_files(target) == sorted(second["files"] + appended["files"])
    assert read_dataset(target).num_rows == 2000

    refused = run_cli({**job, "target": {"path": str(target), "mode": "error_if_exists"}})
    assert refused.code == 1
    assert refused.payload["status"] == "error" and "already holds" in refused.payload["message"]
    assert data_files(target) == sorted(second["files"] + appended["files"])

    fresh = lake / "events_fresh"
    assert cli({**job, "target": {"path": str(fresh), "mode": "error_if_exists"}}).payload["rows"] == 1000


def test_partition_by_and_overwrite_removes_old_partitions(pg_tables: Database, cli, lake: Path):
    target = lake / "by_country"
    job = {
        "source": pg_tables.source(table="sales.events"),
        "target": {"path": str(target), "partition_by": ["country"], "compression": "zstd"},
    }
    result = cli(job).payload
    run_id = result["run_id"]
    assert sorted({f.split("/")[0] for f in result["files"]}) == [
        "country=AR",
        "country=BR",
        "country=CL",
        "country=UY",
    ]
    assert [f.split("/")[1] for f in result["files"]] == [f"part-{i:05d}-{run_id}.parquet" for i in range(4)]
    table = read_dataset(target)
    assert table.num_rows == 1000
    metadata = pq.ParquetFile(next(target.rglob("*.parquet"))).metadata
    assert metadata.row_group(0).column(0).compression == "ZSTD"

    narrowed = {
        **job,
        "source": pg_tables.source(query="SELECT * FROM sales.events WHERE country IN ('BR', 'AR')"),
    }
    cli(narrowed)
    assert sorted(p.name for p in target.iterdir()) == ["country=AR", "country=BR"]
    assert read_dataset(target).num_rows == 500


def test_empty_table(pg_tables: Database, cli, lake: Path):
    target = lake / "empty"
    result = cli({"source": pg_tables.source(table="sales.empty_t"), "target": {"path": str(target)}}).payload
    assert result["rows"] == 0
    assert len(result["files"]) == 1  # one Parquet file with the schema and no rows
    table = pq.read_table(target / result["files"][0])
    assert table.num_rows == 0
    assert table.schema.field("amount").type == pa.decimal128(10, 2)
    assert table.column_names == ["id", "country", "amount", "_ingested_at", "_source"]

    partitioned = lake / "empty_partitioned"
    job = {
        "source": pg_tables.source(table="sales.empty_t"),
        "target": {"path": str(partitioned), "partition_by": ["country"]},
    }
    result = cli(job).payload
    assert (result["rows"], result["files"]) == (0, [])  # Spark cannot write a partitioned empty file


@pytest.mark.parametrize(
    "read",
    [{"table": "sales.events"}, {"query": "SELECT id, created_at FROM sales.events;"}],
    ids=["table", "query"],
)
def test_parallel_read_with_computed_bounds(pg_tables: Database, cli, lake: Path, read: dict[str, str]):
    target = lake / f"parallel_{next(iter(read))}"
    job = {
        "source": pg_tables.source(**read),
        "target": {"path": str(target)},
        "engine_options": {"spark": {"partition_column": "id", "num_partitions": 4}},
    }
    result = cli(job)
    assert "computed bounds of id: [1, 1000]" in result.stderr
    assert len(result.payload["files"]) == 4
    ids = read_dataset(target).column("id").to_pylist()
    assert sorted(ids) == list(range(1, 1001))


def test_parallel_read_on_a_timestamp_column_and_predicates(pg_tables: Database, cli, lake: Path):
    by_time = lake / "by_time"
    job = {
        "source": pg_tables.source(table="sales.events"),
        "target": {"path": str(by_time)},
        "engine_options": {"spark": {"partition_column": "created_at", "num_partitions": 3, "coalesce": 2}},
    }
    result = cli(job)
    assert "computed bounds of created_at" in result.stderr
    assert len(result.payload["files"]) == 2  # coalesce
    assert sorted(read_dataset(by_time).column("id").to_pylist()) == list(range(1, 1001))

    by_predicate = lake / "by_predicate"
    job = {
        "source": pg_tables.source(table="sales.events"),
        "target": {"path": str(by_predicate)},
        "engine_options": {
            "spark": {"predicates": ["country = 'BR'", "country <> 'BR'"], "max_records_per_file": 300}
        },
    }
    result = cli(job).payload
    assert result["rows"] == 1000
    assert len(result["files"]) == 4  # BR: 250 rows -> 1 file; others: 750 rows -> 3 files


def test_custom_schema(pg_tables: Database, cli, lake: Path):
    target = lake / "custom"
    job = {
        "source": pg_tables.source(table="sales.all_types"),
        "target": {"path": str(target)},
        "engine_options": {"spark": {"custom_schema": "c_numeric_free STRING, c_int BIGINT"}},
    }
    cli(job)
    schema = schema_of(target)
    assert schema.field("c_numeric_free").type == pa.string()
    assert schema.field("c_int").type == pa.int64()
    assert schema.field("c_time").type == pa.string()  # automatic override still applies


def test_bad_custom_schema_is_exit_2(pg_tables: Database, lake: Path):
    job = {
        "source": pg_tables.source(table="sales.all_types"),
        "target": {"path": str(lake / "x")},
        "engine_options": {"spark": {"custom_schema": "c_int NOT A TYPE ("}},
    }
    assert run_cli(job).code == 2


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"password": "wrong"}, "password authentication failed"),
        ({"table": "sales.missing"}, "does not exist"),
        ({"partition_by": ["nope"]}, "column(s) nope not in the result"),
    ],
)
def test_runtime_failures_are_exit_1_and_leave_the_target_alone(
    pg_tables: Database, lake: Path, change, message
):
    target = lake / "untouched"
    target.mkdir(parents=True)
    (target / "part-00000-old.parquet").write_bytes(b"old")
    source = pg_tables.source(table=change.get("table", "sales.events"))
    job = {"source": source, "target": {"path": str(target), "partition_by": change.get("partition_by", [])}}
    result = run_cli(job, password=change.get("password"))
    assert result.code == 1, result.stderr[-2000:]
    assert result.payload["status"] == "error"
    assert message in result.payload["message"]
    assert all_entries(target) == ["part-00000-old.parquet"]
