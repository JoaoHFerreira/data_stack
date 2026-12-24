"""DuckDB on a lake in a folder. integration/test_query_engine.py asks it the same as Trino."""

from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from deltalake import write_deltalake

from portal_server.connectors import NO_REASON, NOT_THERE, TOO_MUCH, AwayError, duckdb, object_store

SALES = '"lake"."gold_shop"."sales"'
DAYS = [date(2026, 5, 3), date(2026, 5, 31), date(2026, 6, 1), None]
PAID = [Decimal("1.50"), Decimal("2.25"), Decimal("4.00"), None]


@pytest.fixture
def lake(tmp_path):
    folder = tmp_path / "gold/shop/sales"
    folder.mkdir(parents=True)
    paid = pa.array(PAID, pa.decimal128(18, 2))
    table = pa.table(
        {"day": DAYS, "town": ["Olinda", "partner's", None, "x"], "n": [1, 2, 3, 4], "paid": paid}
    )
    pq.write_table(table, folder / "part-0.parquet")
    late = datetime(2026, 5, 31, 23, 30, tzinfo=UTC)
    others = {"silver/shop/parcels": {"sent": [late]}, "bronze/shop/people": {"email": ["a@b"]}}
    for path, columns in others.items():
        (tmp_path / path).mkdir(parents=True)
        pq.write_table(pa.table(columns), tmp_path / path / "part-0.parquet")
    return tmp_path


@pytest.fixture
def engine(lake):
    return duckdb.connect({"PORTAL_DUCKDB": "yes", "PORTAL_LAKE_URI": str(lake)})


def rows(query):
    while query.is_running:
        query.advance()
    return query.rows


def test_it_needs_a_lake():
    with pytest.raises(ValueError, match="PORTAL_LAKE_URI"):
        duckdb.connect({"PORTAL_DUCKDB": "yes"})


def test_only_gold_and_clean_tables_can_be_asked(engine):
    assert rows(engine.registered()) == [
        ["gold_shop", "sales", name] for name in ("day", "town", "n", "paid")
    ]
    with pytest.raises(AwayError, match=NOT_THERE):
        rows(engine.start('SELECT "email" FROM "lake"."bronze_shop"."people"'))
    with pytest.raises(AwayError, match=NOT_THERE):
        rows(engine.start('SELECT "x" FROM "lake"."gold_shop"."gone"'))


def test_a_live_table_cannot_be_asked(engine, lake):
    """It has no personal column here: DuckDB closes it because it is Delta, as Trino does not have it."""
    write_deltalake(str(lake / "silver/online/lines"), pa.table({"line_id": [1], "_cdc_op": ["c"]}))
    with pytest.raises(AwayError, match=NOT_THERE):
        rows(engine.start('SELECT "line_id" FROM "lake"."silver_online"."lines"'))


@pytest.mark.parametrize("zone", ["America/Sao_Paulo", "Asia/Tokyo"])
def test_the_day_of_a_time_is_in_utc_wherever_this_computer_is(engine, monkeypatch, zone):
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        sql = 'SELECT CAST(p.sent AS DATE) FROM "lake"."silver_shop"."parcels" AS p'
        assert rows(engine.start(sql)) == [["2026-05-31"]]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_first_day_of_a_month_is_a_date_as_in_trino(engine):
    query = engine.start(
        f"""SELECT date_trunc('month', "day") AS "day_month", sum("n") AS "n", sum("paid") AS "paid"
        FROM {SALES} WHERE "town" IS DISTINCT FROM 'nobody' GROUP BY 1 ORDER BY 1 DESC LIMIT 1001"""
    )
    assert rows(query) == [
        ["2026-06-01", 3, Decimal("4.00")],
        ["2026-05-01", 3, Decimal("3.75")],
        [None, 4, None],
    ]
    assert "gold_shop" in query.sql, "the person sees the query that was asked"


def test_a_date_and_a_name_with_a_quote_are_values(engine):
    where = """"day" >= DATE '2026-05-31' AND "town" = 'partner''s'"""
    assert rows(engine.start(f'SELECT "day" FROM {SALES} WHERE {where}')) == [["2026-05-31"]]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_text('/etc/passwd')",
        "SELECT * FROM read_parquet('{lake}/bronze/shop/people/part-0.parquet')",
        "COPY (SELECT 1 AS x) TO '{lake}/written.csv'",
        "SET memory_limit = '9GB'",
        "INSTALL httpfs",
    ],
)
def test_a_query_reaches_nothing_else(engine, lake, sql):
    """The page cannot send SQL, so this is a second lock."""
    query = duckdb.Query(sql.format(lake=lake), _run)
    with pytest.raises(AwayError, match=NO_REASON):
        rows(query)
    assert not (lake / "written.csv").exists()


def _run(query):
    query.connection.execute("SET lock_configuration = true")
    query.connection.execute(query.sql)


def test_a_query_that_needs_too_much_memory_is_stopped(engine):
    many = "SELECT count(*) FROM (SELECT DISTINCT a.range * 100000 + b.range, repeat('x', 50) FROM "
    query = duckdb.Query(f"{many} range(20000) a, range(2000) b)", _run)
    with pytest.raises(AwayError, match=TOO_MUCH):
        rows(query)


def test_a_cancelled_query_stops(engine):
    query = duckdb.Query(
        "SELECT count(*) FROM range(1000000) a, range(1000000) b WHERE a.range * b.range = 7", _run
    )
    query.advance()
    assert query.is_running
    start = time.monotonic()
    query.cancel()
    assert time.monotonic() - start < duckdb.CANCEL_SECONDS
    assert not query.is_running
    query.cancel()


def test_a_cancelled_visit_reads_no_more_tables(engine, lake, monkeypatch):
    (lake / "gold/shop/stock").mkdir()
    read, going, go_on = [], threading.Event(), threading.Event()

    def table(_, path, live):
        read.append(path)
        going.set()
        go_on.wait(5)

    monkeypatch.setattr(object_store.Store, "table", table)
    query = engine.registered()
    assert going.wait(5)
    threading.Timer(0.2, go_on.set).start()
    query.cancel()
    assert len(read) == 1
