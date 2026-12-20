"""Shared state of a workload run: connections, pools of candidate rows, caches,
and per-transaction operation accounting.

Determinism: every random decision comes from seeded ``Rand`` streams, every pool
is loaded with ``ORDER BY`` and refreshed after a fixed number of transactions
(not after a time interval), so ``--once N`` with the same seed on the same
starting data performs the same operations.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from oltp_simulator.config import Config
from oltp_simulator.db import MySqlConnection, PgConnection, connect_mysql, connect_pg
from oltp_simulator.generators.commerce import PricedProduct
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.generators.people import PeopleFactory
from oltp_simulator.rng import Rand, cumulative, zipf_weights

OpKey = tuple[str, str, str]  # (database, table, insert|update|delete)


class Skip(Exception):
    """The scenario does not apply right now (empty pool, row changed state)."""


class Pool:
    """Candidate ids for a scenario. Random take, deterministic for a given rng."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.items: list[int] = []
        self._set: set[int] = set()

    def replace(self, ids: Sequence[int]) -> None:
        self.items = list(ids)
        self._set = set(self.items)

    def add(self, item: int) -> None:
        if item not in self._set:
            self._set.add(item)
            self.items.append(item)

    def discard(self, item: int) -> None:
        if item in self._set:
            self._set.discard(item)
            self.items.remove(item)

    def take(self, rng: Rand) -> int:
        if not self.items:
            raise Skip(f"pool {self.name} is empty")
        i = rng.randrange(len(self.items))
        self.items[i], self.items[-1] = self.items[-1], self.items[i]
        item = self.items.pop()
        self._set.discard(item)
        return item

    def __len__(self) -> int:
        return len(self.items)


@dataclass
class CatalogEntry:
    product_id: int
    sku: str
    name: str
    weight_kg: Decimal
    prices: dict[str, Decimal]  # currency -> current effective price


#: pool name -> (database, query). Queries must ORDER BY for determinism.
POOL_QUERIES: dict[str, tuple[str, str]] = {
    "pending_payments": (
        "postgres",
        "SELECT p.payment_id FROM sales.payments p JOIN sales.orders o USING (order_id) "
        "WHERE p.status IN ('pending', 'authorized') AND o.status = 'pending' "
        "ORDER BY p.payment_id DESC LIMIT %s",
    ),
    "paid_orders": (
        "postgres",
        "SELECT order_id FROM sales.orders WHERE status = 'paid' ORDER BY order_id DESC LIMIT %s",
    ),
    "cancellable_orders": (
        "postgres",
        "SELECT order_id FROM sales.orders WHERE status IN ('pending', 'paid', 'processing') "
        "ORDER BY order_id DESC LIMIT %s",
    ),
    "editable_orders": (
        "postgres",
        "SELECT order_id FROM sales.orders WHERE status = 'pending' ORDER BY order_id DESC LIMIT %s",
    ),
    "delivered_orders": (
        "postgres",
        "SELECT o.order_id FROM sales.orders o WHERE o.status = 'delivered' AND NOT EXISTS "
        "(SELECT 1 FROM sales.refunds r WHERE r.order_id = o.order_id) ORDER BY o.order_id DESC LIMIT %s",
    ),
    "open_refunds": (
        "postgres",
        "SELECT refund_id FROM sales.refunds WHERE status IN ('requested', 'approved') "
        "ORDER BY refund_id DESC LIMIT %s",
    ),
    "deletable_customers": (
        "postgres",
        "SELECT c.customer_id FROM crm.customers c WHERE NOT EXISTS "
        "(SELECT 1 FROM sales.orders o WHERE o.customer_id = c.customer_id) "
        "ORDER BY c.customer_id DESC LIMIT %s",
    ),
    "active_shipments": (
        "mysql",
        "SELECT shipment_id FROM shipments WHERE status NOT IN ('delivered', 'cancelled') "
        "ORDER BY shipment_id DESC LIMIT %s",
    ),
    "open_purchase_orders": (
        "mysql",
        "SELECT po_id FROM purchase_orders WHERE status IN ('draft', 'submitted', 'confirmed') "
        "ORDER BY po_id DESC LIMIT %s",
    ),
}


class Context:
    def __init__(self, cfg: Config, seed: int) -> None:
        self.cfg = cfg
        self.seed = seed
        self.connect()
        # Salt = the starting state, so a second run with the same seed on the same
        # databases does not regenerate the same UUIDs/codes, while the same seed on
        # the same starting data still replays exactly.
        self.salt = self.start_marker()
        self.rng = Rand(seed, "workload", self.salt)
        self.mess = Messifier(Rand(seed, "workload-mess", self.salt), cfg.seed.messiness)
        self.people = PeopleFactory(
            seed, f"workload-{self.salt}", cfg.seed.locales, cfg.seed.messiness, cfg.seed.reference_time.date()
        )
        self.pools: dict[str, Pool] = {name: Pool(name) for name in POOL_QUERIES}
        self.catalog: list[CatalogEntry] = []
        self.catalog_cum: list[float] = []
        self.warehouses: dict[int, dict[str, Any]] = {}
        self.wh_by_country: dict[str, list[int]] = {}
        self.id_ranges: dict[str, tuple[int, int]] = {}
        self.pending_ops: Counter[OpKey] = Counter()

    def start_marker(self) -> str:
        pg = self.pg_one(
            "SELECT (SELECT coalesce(max(order_id), 0) FROM sales.orders), "
            "(SELECT coalesce(max(customer_id), 0) FROM crm.customers), "
            "(SELECT coalesce(max(payment_id), 0) FROM sales.payments)"
        )
        my = self.my_one(
            "SELECT (SELECT coalesce(max(shipment_id), 0) FROM shipments), "
            "(SELECT coalesce(max(po_id), 0) FROM purchase_orders)"
        )
        self.pg.rollback()
        self.my.rollback()
        return "-".join(str(v) for v in (*pg, *my))

    # ------------------------------------------------------------------ connections
    pg: PgConnection
    my: MySqlConnection

    def connect(self) -> None:
        self.pg = connect_pg(self.cfg.postgres)
        self.my = connect_mysql(self.cfg.mysql)

    def close(self) -> None:
        for conn in (getattr(self, "pg", None), getattr(self, "my", None)):
            if conn is None:
                continue
            with contextlib.suppress(Exception):
                conn.rollback()
            with contextlib.suppress(Exception):
                conn.close()

    def reconnect(self) -> None:
        self.close()
        self.connect()

    def commit(self) -> Counter[OpKey]:
        """Commit MySQL first, then Postgres (see README: cross-database ordering)."""
        self.my.commit()
        self.pg.commit()
        ops, self.pending_ops = self.pending_ops, Counter()
        return ops

    def rollback(self) -> None:
        self.pending_ops = Counter()
        for conn in (self.my, self.pg):
            with contextlib.suppress(Exception):
                conn.rollback()

    # ------------------------------------------------------------------ SQL helpers
    def count_op(self, db: str, table: str | None, op: str | None, n: int) -> None:
        if table and op and n > 0:
            self.pending_ops[(db, table, op)] += n

    def pg_exec(
        self, sql: str, params: Sequence[Any] | None = None, table: str | None = None, op: str | None = None
    ) -> Any:
        cur = self.pg.execute(sql, params)  # type: ignore[arg-type]
        self.count_op("postgres", table, op, cur.rowcount)
        return cur

    def pg_many(self, sql: str, params: Sequence[Sequence[Any]], table: str, op: str) -> None:
        with self.pg.cursor() as cur:
            cur.executemany(sql, params)  # type: ignore[arg-type]
        self.count_op("postgres", table, op, len(params))

    def pg_one(self, sql: str, params: Sequence[Any] | None = None) -> Any:
        return self.pg.execute(sql, params).fetchone()  # type: ignore[arg-type]

    def pg_all(self, sql: str, params: Sequence[Any] | None = None) -> list[Any]:
        return self.pg.execute(sql, params).fetchall()  # type: ignore[arg-type]

    def my_exec(
        self, sql: str, params: Sequence[Any] | None = None, table: str | None = None, op: str | None = None
    ) -> Any:
        cur = self.my.cursor()
        cur.execute(sql, params)
        self.count_op("mysql", table, op, cur.rowcount)
        return cur

    def my_one(self, sql: str, params: Sequence[Any] | None = None) -> Any:
        with self.my.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()

    def my_all(self, sql: str, params: Sequence[Any] | None = None) -> list[Any]:
        with self.my.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())

    # ------------------------------------------------------------------ caches and pools
    def refresh(self) -> None:
        """Reload pools, catalogue and id ranges from the databases (read-only)."""
        size = self.cfg.workload.pool_size
        for name, (db, sql) in POOL_QUERIES.items():
            rows = self.pg_all(sql, (size,)) if db == "postgres" else self.my_all(sql, (size,))
            self.pools[name].replace([r[0] for r in rows])
        rows = self.pg_all(
            "SELECT p.product_id, p.sku, p.name, p.unit_weight_kg, pp.currency, "
            "COALESCE(pp.sale_price, pp.list_price) "
            "FROM sales.products p JOIN sales.product_prices pp ON pp.product_id = p.product_id AND pp.valid_to IS NULL "
            "WHERE p.deleted_at IS NULL AND p.is_active ORDER BY p.product_id, pp.currency"
        )
        by_id: dict[int, CatalogEntry] = {}
        for pid, sku, name, weight, currency, price in rows:
            entry = by_id.setdefault(pid, CatalogEntry(pid, sku, name, weight, {}))
            entry.prices[currency] = price
        self.catalog = list(by_id.values())
        # popularity: Zipf over a permutation seeded by the workload seed
        order = list(range(len(self.catalog)))
        Rand(self.seed, "workload-popularity").shuffle(order)
        z = zipf_weights(len(self.catalog))
        weights = [0.0] * len(self.catalog)
        for rank, idx in enumerate(order):
            weights[idx] = z[rank]
        self.catalog_cum = cumulative(weights)
        self.warehouses = {
            r[0]: {"warehouse_id": r[0], "city": r[1], "state_code": r[2], "country_code": r[3]}
            for r in self.my_all(
                "SELECT warehouse_id, city, state_code, country_code FROM warehouses "
                "WHERE is_active = 1 ORDER BY warehouse_id"
            )
        }
        self.wh_by_country = {}
        for wid, w in self.warehouses.items():
            self.wh_by_country.setdefault(w["country_code"], []).append(wid)
        for key, sql in (
            ("customers", "SELECT min(customer_id), max(customer_id) FROM crm.customers"),
            ("products", "SELECT min(product_id), max(product_id) FROM sales.products"),
        ):
            lo, hi = self.pg_one(sql)
            self.id_ranges[key] = (lo or 0, hi or 0)
        lo, hi = self.my_one("SELECT min(inventory_id), max(inventory_id) FROM inventory")
        self.id_ranges["inventory"] = (lo or 0, hi or 0)
        self.pg.rollback()
        self.my.rollback()

    def random_id(self, key: str) -> int:
        lo, hi = self.id_ranges.get(key, (0, 0))
        if hi <= 0:
            raise Skip(f"no {key}")
        return self.rng.randint(lo, hi)

    def pick_products(self, currency: str, n: int) -> list[PricedProduct]:
        if not self.catalog:
            raise Skip("empty catalogue")
        out: list[PricedProduct] = []
        seen: set[int] = set()
        for _ in range(n * 5):
            if len(out) == n:
                break
            e = self.rng.pick_cum(self.catalog, self.catalog_cum)
            if e.product_id in seen or currency not in e.prices:
                continue
            seen.add(e.product_id)
            out.append(PricedProduct(e.product_id, e.sku, e.name, e.prices[currency], e.weight_kg))
        if not out:
            raise Skip(f"no product priced in {currency}")
        return out

    def catalog_entry(self, product_id: int) -> CatalogEntry | None:
        for e in self.catalog:
            if e.product_id == product_id:
                return e
        return None
