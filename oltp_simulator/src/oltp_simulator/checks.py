"""Business invariants across both databases.

The same checks run on generated rows held in memory (unit tests, no database)
and on the live databases (``oltp-sim stats --check``, integration tests): both
sides first build a ``CheckData`` and ``run_checks`` only looks at that.

Invariants (each must hold after the seed and after any workload run that was
stopped gracefully):

* ``skus_exist`` -- every SKU used in MySQL exists in ``commerce.sales.products``.
* ``shipment_orders_exist`` -- every shipment's (order_id, order_number) is a Postgres order.
* ``shipment_items_match`` -- shipment items are lines of that order, and the
  non-cancelled shipments of an order ship each line's exact quantity.
* ``inventory_matches_ledger`` -- ``quantity_on_hand`` == sum of stock movements.
* ``reservations_match`` -- ``quantity_reserved`` == quantity in not-yet-shipped shipments.
* ``order_totals`` -- every order has lines and ``subtotal`` == sum(line_total).
* ``order_status_vs_shipments`` -- the Postgres order status agrees with the MySQL shipments.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from oltp_simulator.config import Config
from oltp_simulator.db import connect_mysql, connect_pg

PRE_SHIP = {"created", "picking", "packed"}
SHIPPED = {"shipped", "in_transit", "out_for_delivery", "delivered"}
MYSQL_SKU_TABLES = ("inventory", "stock_movements", "supplier_products", "purchase_order_lines")


@dataclass
class CheckData:
    product_skus: set[str] = field(default_factory=set)
    #: order_id -> (order_number, status, subtotal)
    orders: dict[int, tuple[str, str, Decimal]] = field(default_factory=dict)
    #: order_id -> sum(line_total), count
    item_sums: dict[int, tuple[Decimal, int]] = field(default_factory=dict)
    #: order_item_id -> (order_id, sku, quantity)
    items: dict[int, tuple[int, str, int]] = field(default_factory=dict)
    #: table -> skus used there
    mysql_skus: dict[str, set[str]] = field(default_factory=dict)
    #: (shipment_id, order_id, order_number, warehouse_id, status, items)
    shipments: list[tuple[int, int, str, int, str, list[dict[str, Any]]]] = field(default_factory=list)
    #: (warehouse_id, sku) -> (on_hand, reserved)
    inventory: dict[tuple[int, str], tuple[int, int]] = field(default_factory=dict)
    #: (warehouse_id, sku) -> sum(quantity)
    movement_sums: dict[tuple[int, str], int] = field(default_factory=dict)


@dataclass
class CheckResult:
    name: str
    ok: bool
    checked: int
    problems: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "checked": self.checked,
            "problems": self.problems[:10],
            "problem_count": len(self.problems),
        }


def _items_json(value: Any) -> list[dict[str, Any]]:
    return json.loads(value) if isinstance(value, (str, bytes)) else list(value)


def from_rows(tables: Mapping[str, Iterable[Mapping[str, Any]]]) -> CheckData:
    """Build CheckData from generated rows (dicts keyed by column name)."""
    d = CheckData()
    d.product_skus = {r["sku"] for r in tables.get("sales.products", [])}
    d.orders = {
        r["order_id"]: (r["order_number"], r["status"], r["subtotal"]) for r in tables.get("sales.orders", [])
    }
    sums: dict[int, list[Any]] = defaultdict(lambda: [Decimal("0"), 0])
    for r in tables.get("sales.order_items", []):
        d.items[r["order_item_id"]] = (r["order_id"], r["sku"], r["quantity"])
        s = sums[r["order_id"]]
        s[0] += r["line_total"]
        s[1] += 1
    d.item_sums = {k: (v[0], v[1]) for k, v in sums.items()}
    d.mysql_skus = {t: {r["sku"] for r in tables.get(t, [])} for t in MYSQL_SKU_TABLES}
    d.shipments = [
        (
            r["shipment_id"],
            r["order_id"],
            r["order_number"],
            r["warehouse_id"],
            r["status"],
            _items_json(r["items"]),
        )
        for r in tables.get("shipments", [])
    ]
    d.inventory = {
        (r["warehouse_id"], r["sku"]): (r["quantity_on_hand"], r["quantity_reserved"])
        for r in tables.get("inventory", [])
    }
    ms: dict[tuple[int, str], int] = defaultdict(int)
    for r in tables.get("stock_movements", []):
        ms[(r["warehouse_id"], r["sku"])] += r["quantity"]
    d.movement_sums = dict(ms)
    return d


def from_databases(cfg: Config) -> CheckData:
    d = CheckData()
    with connect_pg(cfg.postgres) as pg:
        d.product_skus = {r[0] for r in pg.execute("SELECT sku FROM sales.products").fetchall()}
        d.orders = {
            r[0]: (r[1], r[2], r[3])
            for r in pg.execute(
                "SELECT order_id, order_number, status::text, subtotal FROM sales.orders"
            ).fetchall()
        }
        for oid, total, n in pg.execute(
            "SELECT order_id, sum(line_total), count(*) FROM sales.order_items GROUP BY order_id"
        ).fetchall():
            d.item_sums[oid] = (total, n)
        d.items = {
            r[0]: (r[1], r[2], r[3])
            for r in pg.execute(
                "SELECT order_item_id, order_id, sku, quantity FROM sales.order_items"
            ).fetchall()
        }
    my = connect_mysql(cfg.mysql)
    try:
        with my.cursor() as cur:
            for t in MYSQL_SKU_TABLES:
                cur.execute(f"SELECT DISTINCT sku FROM `{t}`")
                d.mysql_skus[t] = {r[0] for r in cur.fetchall()}
            cur.execute(
                "SELECT shipment_id, order_id, order_number, warehouse_id, status, items FROM shipments"
            )
            d.shipments = [(r[0], r[1], r[2], r[3], r[4], _items_json(r[5])) for r in cur.fetchall()]
            cur.execute("SELECT warehouse_id, sku, quantity_on_hand, quantity_reserved FROM inventory")
            d.inventory = {(r[0], r[1]): (r[2], r[3]) for r in cur.fetchall()}
            cur.execute(
                "SELECT warehouse_id, sku, SUM(quantity) FROM stock_movements GROUP BY warehouse_id, sku"
            )
            d.movement_sums = {(r[0], r[1]): int(r[2]) for r in cur.fetchall()}
    finally:
        my.close()
    return d


def run_checks(d: CheckData) -> list[CheckResult]:
    return [
        _skus_exist(d),
        _shipment_orders_exist(d),
        _shipment_items_match(d),
        _inventory_matches_ledger(d),
        _reservations_match(d),
        _order_totals(d),
        _order_status_vs_shipments(d),
    ]


def _result(name: str, checked: int, problems: list[str]) -> CheckResult:
    return CheckResult(name, not problems, checked, problems)


def _skus_exist(d: CheckData) -> CheckResult:
    problems = [
        f"{t}: sku {s} not in sales.products"
        for t, skus in d.mysql_skus.items()
        for s in sorted(skus - d.product_skus)
    ]
    problems += [
        f"shipments {sid}: item sku {it['sku']} not in sales.products"
        for sid, *_, items in d.shipments
        for it in items
        if it["sku"] not in d.product_skus
    ]
    return _result("skus_exist", sum(len(s) for s in d.mysql_skus.values()), problems)


def _shipment_orders_exist(d: CheckData) -> CheckResult:
    problems = []
    for sid, oid, number, *_ in d.shipments:
        o = d.orders.get(oid)
        if o is None:
            problems.append(f"shipment {sid}: order_id {oid} not in sales.orders")
        elif o[0] != number:
            problems.append(f"shipment {sid}: order_number {number} != {o[0]} for order_id {oid}")
    return _result("shipment_orders_exist", len(d.shipments), problems)


def _shipment_items_match(d: CheckData) -> CheckResult:
    problems = []
    shipped_qty: dict[int, int] = defaultdict(int)
    orders_with_shipments: set[int] = set()
    shipment_items = [(sid, oid, status, it) for sid, oid, _, _, status, items in d.shipments for it in items]
    for sid, oid, status, it in shipment_items:
        item = d.items.get(it["order_item_id"])
        if item is None or item[0] != oid or item[1] != it["sku"]:
            problems.append(f"shipment {sid}: item {it} is not a line of order {oid}")
        elif status != "cancelled":
            shipped_qty[it["order_item_id"]] += it["quantity"]
            orders_with_shipments.add(oid)
    for iid, (oid, _, qty) in d.items.items():
        if oid in orders_with_shipments and shipped_qty.get(iid, 0) != qty:
            problems.append(f"order_item {iid} (order {oid}): ships {shipped_qty.get(iid, 0)} of {qty}")
    return _result("shipment_items_match", len(d.shipments), problems)


def _inventory_matches_ledger(d: CheckData) -> CheckResult:
    problems = []
    for key, (on_hand, _) in d.inventory.items():
        ledger = d.movement_sums.get(key, 0)
        if on_hand != ledger:
            problems.append(f"inventory {key}: on_hand {on_hand} != ledger {ledger}")
        if on_hand < 0:
            problems.append(f"inventory {key}: negative on_hand {on_hand}")
    for key in d.movement_sums.keys() - d.inventory.keys():
        problems.append(f"stock_movements {key}: no inventory row")
    return _result("inventory_matches_ledger", len(d.inventory), problems)


def _reservations_match(d: CheckData) -> CheckResult:
    expected: dict[tuple[int, str], int] = defaultdict(int)
    for _, _, _, wh, status, items in d.shipments:
        if status in PRE_SHIP:
            for it in items:
                expected[(wh, it["sku"])] += it["quantity"]
    problems = [
        f"inventory {k}: reserved {v[1]} != pending shipments {expected.get(k, 0)}"
        for k, v in d.inventory.items()
        if v[1] != expected.get(k, 0)
    ]
    problems += [
        f"pending shipments reserve {k} but there is no inventory row"
        for k in expected.keys() - d.inventory.keys()
    ]
    return _result("reservations_match", len(d.inventory), problems)


def _order_totals(d: CheckData) -> CheckResult:
    problems = []
    for oid, (_, _, subtotal) in d.orders.items():
        s = d.item_sums.get(oid)
        if s is None:
            problems.append(f"order {oid}: has no lines")
        elif s[0] != subtotal:
            problems.append(f"order {oid}: subtotal {subtotal} != sum(line_total) {s[0]}")
    return _result("order_totals", len(d.orders), problems)


def _shipments_fit_status(status: str, active: list[str]) -> bool:
    all_delivered = all(s == "delivered" for s in active)
    rules: dict[str, Callable[[], bool]] = {
        "pending": lambda: not active,
        "paid": lambda: not active,
        "processing": lambda: bool(active) and all(s in PRE_SHIP for s in active),
        "shipped": lambda: any(s in SHIPPED for s in active) and not all_delivered,
        "delivered": lambda: bool(active) and all_delivered,
        "refunded": lambda: bool(active) and all_delivered,
        "cancelled": lambda: not active,
    }
    rule = rules.get(status)
    return rule() if rule else True


def _order_status_vs_shipments(d: CheckData) -> CheckResult:
    by_order: dict[int, list[str]] = defaultdict(list)
    for _, oid, _, _, status, _ in d.shipments:
        by_order[oid].append(status)
    problems = []
    for oid, (_, status, _) in d.orders.items():
        active = [s for s in by_order.get(oid, []) if s != "cancelled"]
        if not _shipments_fit_status(status, active):
            problems.append(f"order {oid} is {status} but its shipments are {by_order.get(oid, [])}")
    return _result("order_status_vs_shipments", len(d.orders), problems)
