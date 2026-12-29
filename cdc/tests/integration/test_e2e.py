"""End to end: database -> Debezium -> Kafka -> cdc-applier -> Delta silver, for Postgres and MySQL.

The tests of one engine run in order and build on each other (one connector per engine).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import boto3
import psycopg
import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pymysql
import pytest
from deltalake import DeltaTable
from psycopg.rows import dict_row

import cdcctl
from conftest import (
    CONNECT_URL,
    KAFKA,
    MY,
    PG,
    Source,
    norm,
    read_delta,
    record_result,
    reset_kafka,
    run_applier,
    wait_settled,
    wait_until,
)

CUSTOMERS = [
    "id",
    "name",
    "email",
    "balance",
    "amount",
    "active",
    "birth_date",
    "created_at",
    "updated_at",
    "profile",
    "note",
]
ITEMS = ["order_id", "line_no", "sku", "qty"]


# ---------------------------------------------------------------------------- sources


def wide_amount(i: int) -> str:
    """38 digits, for a numeric(38,10)."""
    return f"{'-' if i % 2 else ''}1234567890123456789012345678.{i:010d}"


class PgSource(Source):
    kind = "pg"
    db = "cdc_it_pg"
    json_columns = ("profile",)
    columns = CUSTOMERS + ["tags"]

    def _conn(self, dbname: str, autocommit: bool = False):
        return psycopg.connect(
            host=PG["host"],
            port=PG["port"],
            user=PG["user"],
            password=PG["password"],
            dbname=dbname,
            autocommit=autocommit,
            row_factory=dict_row,
        )

    def create(self) -> None:
        with self._conn("postgres", autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {self.db} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {self.db}")
        self.execute(
            "CREATE TABLE public.debezium_signal "
            "(id varchar(64) PRIMARY KEY, type varchar(32) NOT NULL, data text)",
            """CREATE TABLE public.customers (id int PRIMARY KEY, name text NOT NULL, email varchar(200),
               balance numeric(12,2), amount numeric(38,10), active boolean, birth_date date,
               created_at timestamptz NOT NULL DEFAULT now(),
               updated_at timestamp(6), tags text[], profile jsonb, note text)""",
            """CREATE TABLE public.order_items (order_id bigint, line_no int, sku text, qty int,
               PRIMARY KEY (order_id, line_no))""",
        )

    def execute(self, *statements: str) -> None:
        with self._conn(self.db) as conn:
            for statement in statements:
                conn.execute(statement)
            conn.commit()

    def query(self, sql: str) -> list[dict[str, Any]]:
        with self._conn(self.db) as conn:
            return list(conn.execute(sql).fetchall())

    def topic(self, table: str) -> str:
        return f"cdc.it.pg.public.{table}"

    def customer_values(self, i: int, name: str) -> str:
        return (
            f"({i}, '{name}', 'c{i}@x.io', {i * 1.25:.2f}, {wide_amount(i)}, {'true' if i % 2 else 'false'}, "
            f"'1990-01-{i % 28 + 1:02d}',"
            f" now(), '2024-01-01 10:00:00.{i:06d}', '{{\"i\": {i}}}', 'note {i}', ARRAY['t{i}', 'x'])"
        )

    def connector_vars(self) -> dict[str, str]:
        return {
            "TEMPLATE": "postgres",
            "DOMAIN": "it",
            "SOURCE_NAME": "pg",
            "DB_HOST": PG["host"],
            "DB_PORT": PG["port"],
            "DB_NAME": self.db,
            "DB_USER": PG["user"],
            "TABLE_INCLUDE_LIST": "public.customers,public.order_items",
            "TOPIC_PARTITIONS": "3",
            "SLOT_NAME": "cdc_it_pg",
            "PUBLICATION_NAME": "cdc_it_pg",
            "HEARTBEAT_INTERVAL_MS": "5000",
        }

    def drop(self) -> None:
        self.unregister()
        with self._conn("postgres", autocommit=True) as conn:
            for _ in range(30):
                active = conn.execute(
                    "SELECT active FROM pg_replication_slots WHERE slot_name = 'cdc_it_pg'"
                ).fetchone()
                if active is None:
                    break
                if not active["active"]:
                    conn.execute("SELECT pg_drop_replication_slot('cdc_it_pg')")
                    break
                time.sleep(1)
            conn.execute(f"DROP DATABASE IF EXISTS {self.db} WITH (FORCE)")


class MySource(Source):
    kind = "my"
    db = "cdc_it_my"
    json_columns = ("profile",)
    columns = CUSTOMERS

    def _conn(self, database=None):
        return pymysql.connect(
            host=MY["host"],
            port=int(MY["port"]),
            user=MY["user"],
            password=MY["password"],
            database=database,
            cursorclass=pymysql.cursors.DictCursor,
            init_command="SET time_zone = '+00:00'",
        )

    def create(self) -> None:
        conn = self._conn()
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {self.db}")
            cur.execute(f"CREATE DATABASE {self.db}")
        conn.close()
        self.execute(
            "CREATE TABLE debezium_signal (id VARCHAR(64) PRIMARY KEY, type VARCHAR(32) NOT NULL, data TEXT)",
            """CREATE TABLE customers (id INT PRIMARY KEY, name VARCHAR(100) NOT NULL, email VARCHAR(200),
               balance DECIMAL(12,2), amount DECIMAL(38,10), active TINYINT(1), birth_date DATE,
               created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), updated_at DATETIME(6),
               profile JSON, note TEXT)""",
            "CREATE TABLE order_items (order_id BIGINT, line_no INT, sku VARCHAR(50), qty INT, "
            "PRIMARY KEY (order_id, line_no))",
        )

    def execute(self, *statements: str) -> None:
        conn = self._conn(self.db)
        try:
            with conn.cursor() as cur:
                for statement in statements:
                    cur.execute(statement)
            conn.commit()
        finally:
            conn.close()

    def query(self, sql: str) -> list[dict[str, Any]]:
        conn = self._conn(self.db)
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                return list(cur.fetchall())
        finally:
            conn.close()

    def topic(self, table: str) -> str:
        return f"cdc.it.my.{self.db}.{table}"

    def customer_values(self, i: int, name: str) -> str:
        return (
            f"({i}, '{name}', 'c{i}@x.io', {i * 1.25:.2f}, {wide_amount(i)}, {i % 2}, "
            f"'1990-01-{i % 28 + 1:02d}',"
            f" CURRENT_TIMESTAMP(6), '2024-01-01 10:00:00.{i:06d}', '{{\"i\": {i}}}', 'note {i}')"
        )

    def connector_vars(self) -> dict[str, str]:
        return {
            "TEMPLATE": "mysql",
            "DOMAIN": "it",
            "SOURCE_NAME": "my",
            "DB_HOST": MY["host"],
            "DB_PORT": MY["port"],
            "DB_USER": MY["user"],
            "SERVER_ID": "184077",
            "DATABASE_INCLUDE_LIST": self.db,
            "TABLE_INCLUDE_LIST": f"{self.db}.customers,{self.db}.order_items",
            "SIGNAL_DATA_COLLECTION": f"{self.db}.debezium_signal",
            "KAFKA_BOOTSTRAP_SERVERS": KAFKA,
            "HEARTBEAT_INTERVAL_MS": "5000",
        }

    def drop(self) -> None:
        self.unregister()
        conn = self._conn()
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {self.db}")
        conn.close()


@pytest.fixture(scope="module", params=["pg", "my"])
def src(request, stack, tmp_path_factory):
    source = (PgSource if request.param == "pg" else MySource)(stack)
    source.create()
    source.lake = tmp_path_factory.mktemp(f"lake-{source.kind}")
    source.execute(
        *(
            f"INSERT INTO customers ({', '.join(source.columns)}) VALUES {source.customer_values(i, f'n{i}')}"
            for i in range(1, 31)
        ),
        "INSERT INTO order_items VALUES (1, 1, 'A', 1), (1, 2, 'B', 2), (2, 1, 'C', 3)",
    )
    try:
        source.register(source.connector_vars())
        yield source
    finally:
        source.drop()


# ---------------------------------------------------------------------------- helpers


def job(src: Source, variant: str, delete_mode: str, base: str | None = None, **extra) -> dict[str, Any]:
    root = base or str(src.lake / variant)
    tables = []
    for table in ("customers", "order_items"):
        entry = {"name": table, "topic": src.topic(table), "target": {"path": f"{root}/silver/{table}"}}
        if extra.get("changelog"):
            entry["changelog"] = {"path": f"{root}/bronze/{table}"}
        tables.append(entry)
    document = {
        "version": 1,
        "source": {"connector": "postgres" if src.kind == "pg" else "mysql"},
        "kafka": {"bootstrap_servers": KAFKA, "group_id": f"cdc-it-{src.kind}-{variant}"},
        "tables": tables,
        "apply": {"delete_mode": delete_mode, "max_batch_seconds": 1},
    }
    if extra.get("s3"):
        document["s3"] = extra["s3"]
    return document


def source_rows(src: Source, table: str) -> dict[Any, dict[str, Any]]:
    columns = (
        src.columns + (["tier"] if getattr(src, "has_tier", False) else []) if table == "customers" else ITEMS
    )
    keys = ["id"] if table == "customers" else ["order_id", "line_no"]
    rows = src.query(f"SELECT {', '.join(columns)} FROM {table}")
    return {tuple(r[k] for k in keys): {c: norm(r[c], c in src.json_columns) for c in columns} for r in rows}


def silver_rows(src: Source, path: str, table: str, soft: bool = False, storage_options=None):
    columns = (
        src.columns + (["tier"] if getattr(src, "has_tier", False) else []) if table == "customers" else ITEMS
    )
    keys = ["id"] if table == "customers" else ["order_id", "line_no"]
    rows = read_delta(path, storage_options)
    if soft:
        rows = [r for r in rows if not r["_deleted"]]
    return {
        tuple(r[k] for k in keys): {c: norm(r.get(c), c in src.json_columns) for c in columns} for r in rows
    }


def assert_equal(src: Source, document: dict[str, Any], soft: bool = False, storage_options=None):
    for entry in document["tables"]:
        expected = source_rows(src, entry["name"])
        actual = silver_rows(src, entry["target"]["path"], entry["name"], soft, storage_options)
        assert actual.keys() == expected.keys(), f"{entry['name']}: keys differ"
        for key in expected:
            assert actual[key] == expected[key], f"{entry['name']} {key}"


def first_target_path(document: dict[str, Any]) -> str:
    return document["tables"][0]["target"]["path"]


def last_json_line(stdout: str) -> dict[str, Any]:
    return json.loads(stdout.strip().splitlines()[-1])


def apply_until_equal(src, document, soft=False, storage_options=None, timeout=90):
    def check():
        code, result, stderr = run_applier(document, "--once")
        assert code == 0, stderr[-3000:]
        try:
            assert_equal(src, document, soft, storage_options)
        except Exception:
            logging.getLogger(__name__).debug("silver not equal to the source yet", exc_info=True)
            return False
        return True

    wait_until(check, timeout=timeout, interval=1, what="silver == source")


def topics(src):
    return [src.topic("customers"), src.topic("order_items")]


# ------------------------------------------------------------------------------ tests


def test_01_snapshot_streaming_hard_and_soft(src):
    hard, soft = job(src, "hard", "hard"), job(src, "soft", "soft")
    apply_until_equal(src, hard)  # initial snapshot (op r)
    v = src.customer_values
    src.execute(
        "UPDATE customers SET balance = balance + 1 WHERE id = 1",
        "UPDATE customers SET balance = balance + 1 WHERE id = 1",
        "UPDATE customers SET balance = balance + 1, name = 'one' WHERE id = 1",
    )  # 3 updates, 1 txn
    for n in range(5):
        src.execute(f"UPDATE customers SET email = 'two-{n}@x.io' WHERE id = 2")
    src.execute("DELETE FROM customers WHERE id = 3")
    src.execute("DELETE FROM customers WHERE id = 4")
    src.execute(f"INSERT INTO customers ({', '.join(src.columns)}) VALUES {v(4, 'four again')}")
    src.execute(
        "DELETE FROM customers WHERE id = 5",
        f"INSERT INTO customers ({', '.join(src.columns)}) VALUES {v(5, 'five again')}",
    )
    src.execute(
        *(f"INSERT INTO customers ({', '.join(src.columns)}) VALUES {v(i, f'new{i}')}" for i in range(31, 41))
    )
    src.execute("UPDATE customers SET name = concat(name, '!') WHERE id BETWEEN 31 AND 35")
    src.execute("UPDATE customers SET id = 1006 WHERE id = 6")  # primary key change: d + c
    src.execute("UPDATE customers SET email = NULL, profile = NULL, birth_date = NULL WHERE id = 7")
    src.execute(
        "INSERT INTO order_items VALUES (3, 1, 'D', 1)",
        "UPDATE order_items SET qty = 9 WHERE order_id = 1",
        "DELETE FROM order_items WHERE order_id = 1 AND line_no = 2",
    )
    wait_settled(topics(src))

    code, result, stderr = run_applier(hard, "--once")
    assert code == 0, stderr
    assert result["status"] == "ok" and result["mode"] == "once"
    assert_equal(src, hard)
    customers = result["tables"]["customers"]
    assert customers["tombstones"] >= 4 and customers["deduplicated"] >= 1

    code, result, stderr = run_applier(soft, "--once")
    assert code == 0, stderr
    assert_equal(src, soft, soft=True)
    rows = {r["id"]: r for r in read_delta(first_target_path(soft))}
    assert rows[3]["_deleted"] is True and rows[3]["_deleted_at"] is not None
    assert rows[6]["_deleted"] is True and rows[1006]["_deleted"] is False
    assert rows[4]["_deleted"] is False and rows[4]["name"] == "four again" and rows[4]["_deleted_at"] is None
    assert rows[5]["_deleted"] is False and rows[5]["name"] == "five again"
    src.jobs = {"hard": hard, "soft": soft}


def test_02_crash_after_table_commit_is_replayed_without_effect(src):
    hard = src.jobs["hard"]
    src.execute(*(f"UPDATE customers SET balance = balance + 10 WHERE id = {i}" for i in range(10, 20)))
    src.execute("DELETE FROM customers WHERE id = 20")
    wait_settled(topics(src))
    code, result, _ = run_applier(hard, "--once", env={"CDC_APPLIER_FAULT": "after_table_commit"})
    assert code == 1 and result["status"] == "error" and "simulated crash" in result["error"]
    assert_equal(src, hard)  # the Delta commit happened, the Kafka commit did not
    code, result, stderr = run_applier(hard, "--once")
    assert code == 0, stderr
    # the group offset was not committed, but the Delta table remembers its offsets (txn
    # actions): the rerun resumes right after them and changes nothing
    assert "(table offset" in stderr
    assert result["inserted"] == result["updated"] == result["deleted"] == 0, result
    assert_equal(src, hard)


def test_03_a_run_from_earliest_changes_nothing(src):
    for variant in ("hard", "soft"):
        document = src.jobs[variant]
        path = first_target_path(document)
        apply_until_equal(src, document, soft=variant == "soft")  # catch up first
        before = sorted((r["id"], r["_cdc_position"], r["name"]) for r in read_delta(path))
        code, result, stderr = run_applier(document, "--once", "--reset-offsets", "earliest")
        assert code == 0, stderr
        assert result["inserted"] == result["updated"] == result["deleted"] == 0, (variant, result["tables"])
        assert sorted((r["id"], r["_cdc_position"], r["name"]) for r in read_delta(path)) == before
        assert_equal(src, document, soft=variant == "soft")


def test_04_new_nullable_column(src):
    kind = "varchar(20)" if src.kind == "my" else "text"
    src.execute(f"ALTER TABLE customers ADD COLUMN tier {kind}")
    src.has_tier = True
    src.execute("UPDATE customers SET tier = 'gold' WHERE id <= 10")
    src.execute(
        f"INSERT INTO customers ({', '.join(src.columns)}, tier) VALUES "
        f"{src.customer_values(50, 'tiered')[:-1]}, 'silver')"
    )
    wait_settled(topics(src))
    for variant in ("hard", "soft"):
        apply_until_equal(src, src.jobs[variant], soft=variant == "soft")


def test_05_unchanged_toast_values_are_kept(src):
    if src.kind != "pg":
        pytest.skip("TOAST placeholders are a Postgres (REPLICA IDENTITY DEFAULT) behaviour")
    src.execute(
        "UPDATE customers SET note = "
        "(SELECT string_agg(md5(random()::text), '') FROM generate_series(1, 800)) WHERE id = 8"
    )
    wait_settled(topics(src))
    apply_until_equal(src, src.jobs["hard"])
    src.execute("UPDATE customers SET balance = 1 WHERE id = 8")  # note unchanged -> placeholder in the event
    wait_settled(topics(src))
    apply_until_equal(src, src.jobs["hard"])
    silver = read_delta(first_target_path(src.jobs["hard"]))
    note = next(r["note"] for r in silver if r["id"] == 8)
    assert len(note) == 800 * 32


def ask_for_a_snapshot(src, table):
    """Run the SQL of `cdcctl signal-sql` on the source."""
    vars_ = src.connector_vars()
    if src.kind == "pg":
        vars_["SIGNAL_DATA_COLLECTION"] = "public.debezium_signal"
    path = Path(f"/tmp/{src.name}-signal.env")
    path.write_text("".join(f"{k}={val}\n" for k, val in vars_.items()))
    proc = subprocess.run(
        [
            sys.executable,
            str(Path(cdcctl.__file__)),
            "signal-sql",
            str(path),
            "--tables",
            table,
            "--id",
            f"it-{time.time_ns()}",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    path.unlink()
    src.execute(proc.stdout.strip().rstrip(";"))


def full_name(src, table):
    return f"{'public' if src.kind == 'pg' else src.db}.{table}"


def test_06_incremental_snapshot_signal(src):
    ask_for_a_snapshot(src, full_name(src, "customers"))
    src.execute("UPDATE customers SET name = 'during resnapshot' WHERE id = 9")
    time.sleep(5)
    wait_settled(topics(src), quiet=5)
    code, result, stderr = run_applier(src.jobs["hard"], "--once")
    assert code == 0, stderr
    assert_equal(src, src.jobs["hard"])


def test_07_s3_target_with_bronze_change_log(src, s3_endpoint):
    endpoint, bucket = s3_endpoint
    s3 = {"endpoint_url": endpoint, "region": "us-east-1", "allow_http": True}
    document = job(src, "s3", "hard", base=f"s3://{bucket}/{src.kind}", changelog=True, s3=s3)
    options = {"AWS_ENDPOINT_URL": endpoint, "AWS_REGION": "us-east-1", "AWS_ALLOW_HTTP": "true"}
    apply_until_equal(src, document, storage_options=options)
    keys = [
        o["Key"]
        for o in boto3.client("s3", endpoint_url=endpoint).list_objects_v2(
            Bucket=bucket, Prefix=f"{src.kind}/bronze/customers/"
        )["Contents"]
    ]
    assert keys and all("/_ingest_date=" in k and k.endswith(".parquet") for k in keys)
    fs = pafs.S3FileSystem(endpoint_override=endpoint.split("//")[1], scheme="http", region="us-east-1")
    log = pa.concat_tables(pq.read_table(f"{bucket}/{key}", filesystem=fs) for key in keys)
    assert log.num_rows >= 50
    assert set(log.column("op").to_pylist()) >= {"r", "c", "u", "d", "tombstone"}


def test_08_docker_image_once(src, tmp_path):
    lake = tmp_path / "lake"
    lake.mkdir()
    os.chmod(lake, 0o777)
    document = job(src, "docker", "hard", base="/lake")
    image = os.environ.get("CDC_APPLIER_IMAGE", "cdc-applier:dev")
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "host",
            "-v",
            f"{lake}:/lake",
            image,
            "--job-json",
            json.dumps(document),
            "--once",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    result = last_json_line(proc.stdout)
    assert result["status"] == "ok"
    local = job(src, "docker", "hard", base=str(lake))
    assert_equal(src, local)


def test_09_maintenance(src):
    document = src.jobs["hard"]
    document = {**document, "maintenance": {"vacuum_retention_hours": 0, "strategy": "compact"}}
    code, result, stderr = run_applier(document, "--maintenance")
    assert code == 0, stderr
    customers = result["tables"]["customers"]
    assert customers["files_vacuumed"] >= 1  # files replaced by earlier MERGEs are gone
    path = first_target_path(document)
    on_disk = [p for p in Path(path).glob("*.parquet")]
    assert len(on_disk) == len(DeltaTable(path).file_uris())
    assert_equal(src, document)


def test_10_latency_continuous(src):
    document = job(src, "latency", "hard")
    document["apply"] = {"max_batch_seconds": 0.2}
    document["maintenance"] = {"optimize_every": None, "vacuum_every": None}
    code, _, stderr = run_applier(document, "--once")
    assert code == 0, stderr
    proc = subprocess.Popen(
        [sys.executable, "-m", "cdc_applier", "--job-json", json.dumps(document)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    path = first_target_path(document)
    latencies = []
    try:
        time.sleep(3)
        for n in range(8):
            key = 7000 + n
            src.execute(
                f"INSERT INTO customers ({', '.join(src.columns)}) VALUES {src.customer_values(key, 'lat')}"
            )
            committed = time.monotonic()
            table = DeltaTable(path)

            def visible(table=table, key=key):
                table.update_incremental()
                return key in table.to_pyarrow_dataset().to_table(columns=["id"]).column("id").to_pylist()

            wait_until(visible, timeout=60, interval=0.05, what=f"row {key}")
            latencies.append(round((time.monotonic() - committed) * 1000))
            time.sleep(0.5)
    finally:
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err[-3000:]
    assert last_json_line(out)["status"] == "ok"
    p50_ms = statistics.median(latencies)
    stats = {"samples_ms": latencies, "p50_ms": p50_ms, "max_ms": max(latencies)}
    record_result(f"latency_{src.kind}", stats)
    print(f"\n{src.kind} end-to-end latency (commit -> visible in Delta): {stats}")
    assert stats["p50_ms"] < 15000


def test_11_reading_a_snapshot_again_brings_no_old_value_back(src):
    document = job(src, "reread", "hard", changelog=True)
    apply_until_equal(src, document)
    src.execute(
        "UPDATE customers SET name = 'after the snapshot' WHERE id = 11",
        "DELETE FROM customers WHERE id = 12",
    )
    wait_settled(topics(src))
    apply_until_equal(src, document)
    code, result, stderr = run_applier(document, "--once", "--reset-offsets", "earliest")
    assert code == 0, stderr
    assert_equal(src, document)
    assert result["replayed_skipped"] > 0
    assert result["inserted"] == result["updated"] == result["deleted"] == 0, result

    # what a restored table lost comes again from the topic, although the group is past it
    DeltaTable(first_target_path(document)).restore(1)
    assert 12 in {row["id"] for row in read_delta(first_target_path(document))}
    code, result, stderr = run_applier(document, "--once")
    assert code == 0, stderr
    assert_equal(src, document)


def test_12_a_removed_column_leaves_no_stored_value(src):
    """docs/runbook.md, "Remove a column": the steps and their order."""
    document = job(src, "remove", "soft", changelog=True)
    apply_until_equal(src, document, soft=True)
    folders = [document["tables"][0][part]["path"] for part in ("target", "changelog")]
    secret = "address-to-erase@x.io"
    src.execute(f"UPDATE customers SET email = '{secret}' WHERE id = 11")
    src.execute("DELETE FROM customers WHERE id = 13")
    wait_settled(topics(src))
    apply_until_equal(src, document, soft=True)
    assert any(row["email"] == secret for row in read_delta(folders[0]))
    items = document["tables"][1]["target"]["path"]
    items_before = DeltaTable(items).version()

    # 1. No applier runs. 2. The connector gets the new configuration, and stops.
    name = src.connector
    config = src.connect.request("GET", f"/connectors/{name}/config")
    config["column.exclude.list"] = ",".join(f"{full_name(src, 'customers')}.{c}" for c in ("email", "note"))
    stop(src)  # so that no task of the old configuration sends the next change
    src.connect.request("PUT", f"/connectors/{name}/config", config)
    resume(src)
    assert_the_old_table_goes_on(src, document, folders[0])
    stop(src)
    # 3. The topic of the table, then its folders. The other table keeps both.
    reset_kafka(src.topic("customers"), "no-group")
    for folder in folders:
        shutil.rmtree(folder)
    # A change while everything is stopped arrives too.
    src.execute("UPDATE customers SET name = 'while it was stopped' WHERE id = 14")
    # 4. The connector starts, and reads the table again.
    resume(src)
    ask_for_a_snapshot(src, full_name(src, "customers"))
    src.columns = [column for column in src.columns if column not in ("email", "note")]
    # 5. The applier starts, with the same group.
    apply_until_equal(src, document, soft=True, timeout=150)

    rows = read_delta(folders[0])
    assert not {"email", "note"} & set(rows[0])
    assert 13 not in {row["id"] for row in rows}, "the history of deleted rows is lost: the runbook says so"
    for folder in folders:
        stored = [file for file in Path(folder).rglob("*") if file.is_file()]
        assert stored
        for file in stored:
            text = str(pq.read_table(file).to_pylist()) if file.suffix == ".parquet" else file.read_text()
            assert "@x.io" not in text and "note 1" not in text, file
    assert DeltaTable(items).version() >= items_before


def assert_the_old_table_goes_on(src, document, path):
    """Until somebody builds the table again: an old row keeps its value, a new row has none."""
    old = next(row["email"] for row in read_delta(path) if row["id"] == 15)
    src.execute(
        "UPDATE customers SET name = 'without email' WHERE id = 15",
        f"INSERT INTO customers ({', '.join(src.columns)}) VALUES {src.customer_values(60, 'without email')}",
    )

    def arrived():
        code, _, stderr = run_applier(document, "--once")
        assert code == 0, stderr
        found = {row["id"]: row["email"] for row in read_delta(path) if row["name"] == "without email"}
        return found == {15: old, 60: None}

    assert old is not None
    wait_until(arrived, what="changes without the column")


def stop(src):
    cdcctl_run("stop", src.connector)
    wait_until(lambda: src._connector_state(src.connector) == "STOPPED", timeout=60, what="stopped connector")


def resume(src):
    cdcctl_run("resume", src.connector)
    status = src.connect.status
    wait_until(lambda: not cdcctl.unhealthy(status(src.connector)), timeout=120, what="running connector")


def cdcctl_run(*arguments):
    command = [sys.executable, str(Path(cdcctl.__file__)), *arguments]
    subprocess.run(command, check=True, env={**os.environ, "CONNECT_URL": CONNECT_URL})
