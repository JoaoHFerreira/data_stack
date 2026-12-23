"""What the user `portal` may do in Trino, and how much. The data portal asks its questions with this name."""

from __future__ import annotations

import io
import json
import random
import time
import urllib.request
from array import array

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import register_tables
from lake import definition
from register_tables import Trino, TrinoError, register

pytestmark = pytest.mark.integration
SALES = "lake.gold_shop.sales"
ENDLESS = (
    "SELECT count(*) FROM UNNEST(sequence(1, 10000)) AS a (x), UNNEST(sequence(1, 10000)) AS b (y), "
    "UNNEST(sequence(1, 10000)) AS c (z) WHERE x + y + z = 0"
)


@pytest.fixture(scope="module")
def lake(s3, bucket, trino_url):
    """Two gold tables, a clean one, and one of another layer that somebody registered by mistake."""

    def write(path, units):
        body = io.BytesIO()
        pq.write_table(pa.table({"units": units}), body)
        s3.put_object(Bucket=bucket, Key=f"{path}/part-00000.parquet", Body=body.getvalue())

    write("gold/shop/sales", [2, 3])
    # Random numbers cannot be compressed: these are 120 MB, and the limit is 100 MB.
    noise = array("q", random.Random(1).randbytes(120_000_000))
    write("gold/shop/big", pa.Array.from_buffers(pa.int64(), len(noise), [None, pa.py_buffer(noise)]))
    write("silver/shop/items", [7])
    write("bronze/shop/items", [7])
    names = ("gold/shop/sales", "gold/shop/big", "silver/shop/items", "bronze/shop/items")
    places = {f"LAKE_{layer}_URI": f"s3://{bucket}/{layer.lower()}" for layer in ("GOLD", "SILVER", "BRONZE")}
    register({name: definition({"units": "bigint"}) for name in names}, {"TRINO_URL": trino_url, **places})


@pytest.fixture
def portal(lake, trino_url, monkeypatch):
    monkeypatch.setattr(register_tables, "USER", "portal")
    return Trino(trino_url).query


def test_it_reads_gold_and_clean_tables(portal):
    assert portal(f"SELECT sum(units) FROM {SALES}") == [[5]]
    assert portal("SELECT units FROM lake.silver_shop.items") == [[7]]
    assert portal("SHOW CATALOGS") == [["lake"]]
    assert portal("SHOW SCHEMAS FROM lake") == [["gold_shop"], ["silver_shop"]]
    names = "SELECT table_schema, table_name FROM lake.information_schema.columns WHERE column_name = 'units'"
    assert sorted(portal(names)) == [["gold_shop", "big"], ["gold_shop", "sales"], ["silver_shop", "items"]]


@pytest.mark.parametrize(
    "statement",
    [
        f"INSERT INTO {SALES} VALUES 1",
        f"DELETE FROM {SALES}",
        f"UPDATE {SALES} SET units = 1",
        f"DROP TABLE {SALES}",
        f"ALTER TABLE {SALES} ADD COLUMN extra bigint",
        f"CREATE TABLE lake.gold_shop.copy AS SELECT * FROM {SALES}",
        "CREATE VIEW lake.gold_shop.view AS SELECT 1 AS one",
        "CREATE SCHEMA lake.other",
        "DROP SCHEMA lake.gold_shop CASCADE",
        # Another layer, another catalog, and what other people ask.
        "SELECT * FROM lake.bronze_shop.items",
        "SELECT * FROM system.metadata.catalogs",
        "SELECT * FROM system.runtime.queries",
        # Its own limits.
        "SET SESSION query_max_run_time = '1h'",
        "SET SESSION query_max_scan_physical_bytes = '1TB'",
    ],
)
def test_it_may_do_nothing_else(portal, statement):
    with pytest.raises(TrinoError, match="Access Denied"):
        portal(statement)


def test_a_query_that_reads_too_much_is_stopped(portal):
    """Trino looks about once a second, so the query has to last longer than the reading does."""
    with pytest.raises(TrinoError, match="limit of 100MB"):
        portal(f"SELECT max(units) FROM lake.gold_shop.big UNION ALL {ENDLESS}")


def test_a_query_that_takes_too_long_is_stopped(portal):
    with pytest.raises(TrinoError, match="maximum time limit of 30.00s"):
        portal(ENDLESS)


def test_the_limits_are_only_for_the_portal(lake, trino_url, monkeypatch):
    monkeypatch.setattr(register_tables, "USER", "metabase")
    assert Trino(trino_url).query("SELECT count(units) FROM lake.gold_shop.big") == [[15_000_000]]


def _send(url, user, method="GET", body=None):
    request = urllib.request.Request(url, body, {"X-Trino-User": user}, method=method)
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read() or "null")


def test_only_three_run_at_the_same_time_and_those_of_others_are_not_seen(lake, trino_url):
    other = _send(f"{trino_url}/v1/statement", "somebody", "POST", ENDLESS.encode())
    sent = [_send(f"{trino_url}/v1/statement", "portal", "POST", ENDLESS.encode()) for _ in range(4)]
    states = {}
    try:
        # A query starts when somebody asks for its result.
        for answer in [other, *sent]:
            _send(answer["nextUri"], "somebody" if answer is other else "portal")
        deadline = time.monotonic() + 20
        while list(states.values()).count("RUNNING") < 3 and time.monotonic() < deadline:
            states = {query["queryId"]: query["state"] for query in _send(f"{trino_url}/v1/query", "portal")}
        assert sorted(states[answer["id"]] for answer in sent) == ["QUEUED", *["RUNNING"] * 3]
        assert other["id"] not in states
    finally:
        for answer in [other, *sent]:
            user = "somebody" if answer is other else "portal"
            _send(f"{trino_url}/v1/query/{answer['id']}", user, "DELETE")
