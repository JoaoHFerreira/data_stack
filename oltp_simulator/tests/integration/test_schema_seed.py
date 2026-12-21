from __future__ import annotations

from collections.abc import Callable

import pytest

from oltp_simulator import checks, schema
from oltp_simulator.config import Config
from oltp_simulator.db import connect_mysql, connect_pg, mysql_database_exists, pg_database_exists
from oltp_simulator.schema.tables import MYSQL_TABLES, PG_TABLES
from oltp_simulator.seed.runner import SeedError, seed
from oltp_simulator.stats import fingerprints, row_counts

pytestmark = pytest.mark.integration


def _pg_tables(cfg: Config) -> set[str]:
    with connect_pg(cfg.postgres) as pg:
        return {
            f"{s}.{t}"
            for s, t in pg.execute(
                "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema IN "
                "('sales', 'crm')"
            )
        }


def _my_tables(cfg: Config) -> set[str]:
    conn = connect_mysql(cfg.mysql)
    with conn.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")
        out = {r[0] for r in cur.fetchall()}
    conn.close()
    return out


def test_schema_apply_and_drop_are_idempotent(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory(seeded=False)
    schema.apply(cfg)  # second apply: no error, nothing duplicated
    assert _pg_tables(cfg) == {t.name for t in PG_TABLES}
    assert _my_tables(cfg) == {t.name for t in MYSQL_TABLES}
    with connect_pg(cfg.postgres) as pg:
        n_triggers = pg.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgname LIKE '%_set_updated_at'"
        ).fetchone()[0]
        pub = pg.execute(
            "SELECT count(*) FROM pg_publication_tables WHERE pubname = 'dbz_commerce'"
        ).fetchone()[0]
        full = pg.execute(
            "SELECT count(*) FROM pg_class WHERE relreplident = 'f' AND relnamespace::regnamespace::text "
            "IN ('sales', 'crm') AND relkind = 'r'"
        ).fetchone()[0]
    assert n_triggers == len(PG_TABLES) and pub == len(PG_TABLES) and full == len(PG_TABLES)
    schema.drop(cfg)
    schema.drop(cfg)
    assert _pg_tables(cfg) == set() and _my_tables(cfg) == set()
    schema.apply(cfg)
    assert _pg_tables(cfg) == {t.name for t in PG_TABLES}
    schema.drop(cfg, database=True)
    schema.drop(cfg, database=True)
    assert not pg_database_exists(cfg.postgres) and not mysql_database_exists(cfg.mysql)
    schema.drop(cfg)  # objects of a missing database: still fine


def test_seed_is_deterministic(db_factory: Callable[..., Config]) -> None:
    a, b = db_factory(), db_factory()
    assert fingerprints(a) == fingerprints(b)
    assert row_counts(a) == row_counts(b) and all(row_counts(a).values())


def test_seed_refuses_non_empty_and_supports_reset(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory()
    before = fingerprints(cfg)
    with pytest.raises(SeedError, match="not empty"):
        seed(cfg)
    assert seed(cfg, if_empty=True).skipped
    seed(cfg, reset=True)
    assert fingerprints(cfg) == before
    other = cfg.with_overrides(seed={"seed": 1})
    seed(other, reset=True)
    assert fingerprints(other) != before


def test_seeded_data_is_consistent_across_databases(seeded_db: Config) -> None:
    results = checks.run_checks(checks.from_databases(seeded_db))
    assert [r.name for r in results if not r.ok] == [], [r.problems[:3] for r in results if not r.ok]
    # explicit cross-db spot checks
    d = checks.from_databases(seeded_db)
    assert d.shipments
    assert all(d.orders[s[1]][0] == s[2] for s in d.shipments)
    assert d.mysql_skus["inventory"] <= d.product_skus


def test_identity_sequences_continue_after_seed(seeded_db: Config) -> None:
    with connect_pg(seeded_db.postgres) as pg:
        max_id = pg.execute("SELECT max(order_id) FROM sales.orders").fetchone()[0]
        nxt = pg.execute("SELECT nextval(pg_get_serial_sequence('sales.orders', 'order_id'))").fetchone()[0]
        pg.rollback()
    assert nxt == max_id + 1


def test_updated_at_is_maintained_in_postgres(seeded_db: Config) -> None:
    with connect_pg(seeded_db.postgres, autocommit=True) as pg:
        c0, u0 = pg.execute(
            "SELECT created_at, updated_at FROM crm.customers WHERE customer_id = 1"
        ).fetchone()
        pg.execute("UPDATE crm.customers SET loyalty_points = loyalty_points WHERE customer_id = 1")  # no-op
        assert pg.execute("SELECT updated_at FROM crm.customers WHERE customer_id = 1").fetchone()[0] == u0
        pg.execute("UPDATE crm.customers SET loyalty_points = loyalty_points + 1 WHERE customer_id = 1")
        c1, u1 = pg.execute(
            "SELECT created_at, updated_at, now() FROM crm.customers WHERE customer_id = 1"
        ).fetchone()[:2]
    assert c1 == c0 and u1 > u0


def test_updated_at_is_maintained_in_mysql(seeded_db: Config) -> None:
    conn = connect_mysql(seeded_db.mysql, autocommit=True)
    with conn.cursor() as cur:
        cur.execute("SELECT created_at, updated_at FROM inventory WHERE inventory_id = 1")
        c0, u0 = cur.fetchone()
        cur.execute("UPDATE inventory SET bin_location = bin_location WHERE inventory_id = 1")
        cur.execute("SELECT updated_at FROM inventory WHERE inventory_id = 1")
        assert cur.fetchone()[0] == u0
        cur.execute("UPDATE inventory SET reorder_point = reorder_point + 1 WHERE inventory_id = 1")
        cur.execute("SELECT created_at, updated_at FROM inventory WHERE inventory_id = 1")
        c1, u1 = cur.fetchone()
    conn.close()
    assert c1 == c0 and u1 > u0


def test_load_data_falls_back_when_local_infile_is_off(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory(seeded=False)
    result = seed(cfg.with_overrides(seed={"mysql_load_method": "load_data", "scale": 0.05}))
    assert result.rows["shipments"] > 0
    assert all(r.ok for r in checks.run_checks(checks.from_databases(cfg)))
