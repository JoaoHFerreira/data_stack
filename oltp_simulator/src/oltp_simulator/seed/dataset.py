"""Deterministic historical dataset for both databases.

``DatasetGenerator(cfg).batches()`` yields ``Batch(table, rows)`` in foreign-key
order; the seed runner loads them, the unit tests inspect them in memory.

How the history is produced:

1. Catalogue (categories, products, SCD2 prices) and customers (+ addresses).
2. Warehouses, suppliers, supplier catalogue; which warehouse carries which SKU;
   an ``opening_balance`` stock movement per (warehouse, sku).
3. Purchase orders over the history window, with ``receipt`` movements.
4. Orders, in ``placed_at`` order. Each order's *whole* lifecycle is simulated
   (payment attempts, fulfilment split across warehouses, carrier events,
   cancellation, post-delivery refund and return) and then cut at
   ``reference_time``: only what happened before it is emitted, and every status
   column is the status as of that instant.
5. Inventory rows last: ``quantity_on_hand`` is exactly the sum of the movements,
   ``quantity_reserved`` exactly the quantity of not-yet-shipped shipments.

Same ``seed`` + same config + same library versions (uv.lock) => same rows.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from oltp_simulator.config import SUPPORTED_LOCALES, SeedConfig
from oltp_simulator.generators import commerce
from oltp_simulator.generators import logistics as lg
from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.catalog import CatalogFactory, ProductInfo, category_rows
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.generators.operations import OperationsFactory, po_number
from oltp_simulator.generators.people import PeopleFactory
from oltp_simulator.rng import Rand, cumulative, money
from oltp_simulator.seed.plan import SeedPlan

Row = dict[str, Any]
H = timedelta(hours=1)
D = timedelta(days=1)
M = timedelta(minutes=1)
S = timedelta(seconds=1)


@dataclass
class Batch:
    table: str
    rows: list[Row]


@dataclass
class CustomerInfo:
    customer_id: int
    locale: str
    country: str
    currency: str
    full_name: str
    created_at: datetime
    deleted_at: datetime | None
    ship: Row  # default shipping address row
    billing_address_id: int


@dataclass
class _Attempt:
    created: datetime
    details: commerce.PaymentDetails
    authorized: datetime | None = None
    captured: datetime | None = None
    failed: datetime | None = None
    reason: str | None = None
    voided: datetime | None = None


@dataclass
class _Shipment:
    warehouse_id: int
    items: list[lg.AllocItem]
    created: datetime
    picking: datetime
    packed: datetime
    shipped: datetime
    transit: list[datetime]
    exception: datetime | None
    ofd: datetime
    delivered: datetime
    carrier: str
    level: str
    transit_days: float
    cancelled: datetime | None = None


@dataclass
class _Buffers:
    tables: dict[str, list[Row]] = field(default_factory=dict)

    def add(self, table: str, row: Row) -> None:
        self.tables.setdefault(table, []).append(row)

    def drain(self, order: tuple[str, ...]) -> Iterator[Batch]:
        for t in order:
            rows = self.tables.pop(t, None)
            if rows:
                yield Batch(t, rows)


ORDER_STREAM_TABLES = (
    "sales.orders",
    "sales.order_items",
    "sales.payments",
    "sales.refunds",
    "shipments",
    "shipment_events",
    "stock_movements",
)


def _hour_weights() -> list[float]:
    # quiet nights, lunch bump, evening peak
    return [
        0.6,
        0.35,
        0.2,
        0.15,
        0.15,
        0.25,
        0.6,
        1.2,
        2.0,
        2.6,
        2.9,
        3.1,
        3.4,
        3.2,
        3.0,
        3.0,
        3.1,
        3.3,
        3.8,
        4.3,
        4.6,
        4.4,
        3.3,
        1.8,
    ]


def _black_friday(year: int) -> datetime:
    d = datetime(year, 11, 1, tzinfo=UTC)
    fridays = [d + timedelta(days=i) for i in range(30) if (d + timedelta(days=i)).weekday() == 4]
    return fridays[3]


class DatasetGenerator:
    def __init__(self, cfg: SeedConfig) -> None:
        self.cfg = cfg
        self.seed = cfg.seed
        self.plan = SeedPlan.from_scale(cfg.scale)
        self.R = cfg.reference_time
        self.start = self.R - timedelta(days=cfg.history_days)
        self.mess = Messifier(Rand(self.seed, "dataset-mess"), cfg.messiness)
        self.buf = _Buffers()
        # counters
        self.ids: dict[str, int] = {}
        # state shared between phases
        self.products: list[ProductInfo] = []
        self.pop_cum: list[float] = []
        self.customers: list[CustomerInfo] = []
        self.customer_created: list[datetime] = []
        self.warehouses: list[Row] = []
        self.wh_by_country: dict[str, list[int]] = {}
        self.carried: set[tuple[int, str]] = set()
        self.balance: dict[tuple[int, str], int] = {}
        self.reserved: dict[tuple[int, str], int] = {}
        self.last_move: dict[tuple[int, str], datetime] = {}
        self.receipts: list[tuple[datetime, int, str, int]] = []
        self.receipt_pos = 0
        self.used_codes: set[str] = set()
        self.expected_units: dict[str, float] = {}
        self.weights: dict[str, Decimal] = {}
        self.suppliers: list[Row] = []
        self.supplier_skus: dict[int, list[Row]] = {}
        self._receipt_rows: list[tuple[datetime, int, str, int, str]] = []

    # ------------------------------------------------------------------ helpers
    def next_id(self, name: str) -> int:
        self.ids[name] = self.ids.get(name, 0) + 1
        return self.ids[name]

    def unique_code(self, make: Any) -> str:
        code = make()
        while code in self.used_codes:
            code = make()
        self.used_codes.add(code)
        return code

    def _move(
        self,
        wh: int,
        sku: str,
        qty: int,
        mtype: str,
        ref_type: str,
        ref_code: str | None,
        at: datetime,
        note: str | None = None,
    ) -> None:
        key = (wh, sku)
        self.balance[key] = self.balance.get(key, 0) + qty
        if at > self.last_move.get(key, at - S):
            self.last_move[key] = at
        self.buf.add(
            "stock_movements",
            {
                "movement_id": self.next_id("movement"),
                "warehouse_id": wh,
                "sku": sku,
                "movement_type": mtype,
                "quantity": qty,
                "reference_type": ref_type,
                "reference_code": ref_code,
                "note": note,
                "occurred_at": at,
                "created_at": at,
                "updated_at": at,
            },
        )

    # ------------------------------------------------------------------ phases
    def batches(self) -> Iterator[Batch]:
        yield from self._catalog()
        yield from self._customers()
        yield from self._operations()
        yield from self._purchase_orders()
        yield from self._orders()
        yield from self._inventory()

    def _catalog(self) -> Iterator[Batch]:
        created = self.start - timedelta(days=1200)
        cats, leaves = category_rows(created)
        yield Batch("sales.categories", cats)
        factory = CatalogFactory(self.seed, self.cfg.messiness, self.R, self.start)
        products, prices, infos, popularity = factory.build(self.plan.products, leaves)
        self.products = infos
        self.weights = {p.sku: p.weight_kg for p in infos}
        self.pop_cum = cumulative(popularity)
        total = sum(popularity)
        units_per_order = 2.0 * 1.45
        for info, w in zip(infos, popularity, strict=True):
            self.expected_units[info.sku] = self.plan.orders * units_per_order * w / total
        yield Batch("sales.products", products)
        yield Batch("sales.product_prices", prices)

    def _customers(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "customers")
        people = PeopleFactory(self.seed, "seed", self.cfg.locales, self.cfg.messiness, self.R.date())
        n = self.plan.customers
        old_start = self.start - timedelta(days=3 * 365)
        times = []
        for _ in range(n):
            if rng.chance(0.6):
                times.append(rng.between(old_start, self.start))
            else:  # growing signups during the window
                frac = math.sqrt(rng.random())
                times.append(self.start + (self.R - D - self.start) * frac)
        times.sort()
        emails: set[str] = set()
        customers: list[Row] = []
        addresses: list[Row] = []
        for i, created in enumerate(times, start=1):
            if i > 10 and self.mess.hit(0.2):
                original = customers[rng.randrange(len(customers))]
                row = people.near_duplicate(i, original, created, emails)
            else:
                row = people.customer(i, created, emails)
            if rng.chance(0.3):
                row["updated_at"] = rng.between(created, self.R)
            if rng.chance(0.02):
                earliest = created + timedelta(days=30)
                if earliest < self.R - D:
                    row["deleted_at"] = rng.between(earliest, self.R - D)
                    row["updated_at"] = max(row["updated_at"], row["deleted_at"])
            customers.append(row)
            addrs = people.addresses_for(len(addresses) + 1, row, created, self.R - D)
            addresses.extend(addrs)
            for a in addrs:
                row["updated_at"] = max(row["updated_at"], a["created_at"])
            ship = addrs[0]
            billing = next((a for a in addrs if a["address_type"] == "billing"), ship)
            country, currency = SUPPORTED_LOCALES[row["locale"]]
            self.customers.append(
                CustomerInfo(
                    i,
                    row["locale"],
                    country,
                    currency,
                    f"{row['first_name'].strip()} {row['last_name'].strip()}",
                    created,
                    row["deleted_at"],
                    ship,
                    billing["address_id"],
                )
            )
            self.customer_created.append(created)
        self.ids["address"] = len(addresses)
        yield Batch("crm.customers", customers)
        yield Batch("crm.addresses", addresses)

    def _operations(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "operations")
        ops = OperationsFactory(self.seed, "seed", self.cfg.messiness)
        created = self.start - timedelta(days=900)
        self.warehouses = ops.warehouses(self.plan.warehouses, created)
        for w in self.warehouses:
            self.wh_by_country.setdefault(w["country_code"], []).append(w["warehouse_id"])
        yield Batch("warehouses", self.warehouses)

        suppliers = [
            ops.supplier(i, rng.between(created, self.start), self.R) for i in range(1, self.plan.suppliers + 1)
        ]
        yield Batch("suppliers", suppliers)

        sp_rows: list[Row] = []
        for p in self.products:
            base_usd = float(p.prices["USD"][-1].list_price)
            chosen = rng.sample(suppliers, k=min(len(suppliers), rng.pick([1, 2, 3], [50, 35, 15])))
            for j, s in enumerate(chosen):
                row = ops.supplier_product(
                    len(sp_rows) + 1, s, p.sku, base_usd, j == 0, max(s["created_at"], p.launched_at - 30 * D)
                )
                sp_rows.append(row)
                self.supplier_skus.setdefault(s["supplier_id"], []).append(row)
        self.suppliers = suppliers
        yield Batch("supplier_products", sp_rows)

        # which warehouse carries which SKU, and the opening balances
        share = self._country_share()
        opening_at = self.start - D + 6 * H
        for p in self.products:
            for country, whs in self.wh_by_country.items():
                carried = [wh for wh in whs if rng.chance(0.75)] or [rng.pick(whs)]
                per_row = self.expected_units[p.sku] * share.get(country, 0.0) / len(carried)
                for wh in carried:
                    self.carried.add((wh, p.sku))
                    qty = 8 + rng.randrange(0, 40) + int(per_row * rng.uniform(0.4, 0.9))
                    self._move(wh, p.sku, qty, "opening_balance", "initial_load", None, opening_at, "Opening balance")
        yield from self.buf.drain(("stock_movements",))

    def _country_share(self) -> dict[str, float]:
        total = sum(self.cfg.locales.values())
        out: dict[str, float] = {}
        for loc, w in self.cfg.locales.items():
            country = SUPPORTED_LOCALES[loc][0]
            out[country] = out.get(country, 0.0) + w / total
        return out

    def _purchase_orders(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "purchase-orders")
        R = self.R
        sup_with_skus = [s for s in self.suppliers if self.supplier_skus.get(s["supplier_id"])]
        pos: list[Row] = []
        lines: list[Row] = []
        receipts_rows: list[tuple[datetime, int, str, int, str]] = []
        for _ in range(self.plan.purchase_orders):
            created = rng.between(self.start, R - H)
            for _attempt in range(10):
                s = rng.pick(sup_with_skus)
                wh = rng.pick(self.warehouses)["warehouse_id"]
                offer = [sp for sp in self.supplier_skus[s["supplier_id"]] if (wh, sp["sku"]) in self.carried]
                if (s["deleted_at"] is None or s["deleted_at"] > created) and len(offer) >= 1:
                    break
            else:
                continue
            chosen = rng.sample(offer, k=min(len(offer), rng.randrange(1, 7)))
            submitted = created + timedelta(hours=rng.uniform(1, 48))
            confirmed = submitted + timedelta(hours=rng.uniform(2, 72))
            lead = max(sp["lead_time_days"] for sp in chosen)
            received = confirmed + timedelta(days=lead * rng.uniform(0.8, 1.3))
            cancelled = rng.between(created, received) if rng.chance(0.05) else None
            if cancelled and cancelled > R:
                cancelled = None
            status, updated = "draft", created
            ordered_at = expected_on = received_at = None
            if cancelled is not None:
                status, updated = "cancelled", cancelled
                if submitted <= cancelled:
                    ordered_at = submitted
            else:
                for st, t in (("submitted", submitted), ("confirmed", confirmed), ("received", received)):
                    if t <= R:
                        status, updated = st, t
                ordered_at = submitted if submitted <= R else None
                if confirmed <= R:
                    expected_on = (confirmed + timedelta(days=lead)).date()
                received_at = received if received <= R else None
            po_id = self.next_id("po")
            number = self.unique_code(lambda: po_number(rng))
            total = Decimal("0")
            for n, sp in enumerate(chosen, start=1):
                mult = sp["min_order_qty"]
                qty = max(mult, int(rng.uniform(20, 200) // mult * mult))
                got = (
                    qty
                    if (received_at and rng.chance(0.85))
                    else (int(qty * rng.uniform(0.8, 0.99)) if received_at else 0)
                )
                got = max(got, 1) if received_at else 0
                total += qty * sp["unit_cost"]
                lines.append(
                    {
                        "po_line_id": self.next_id("po_line"),
                        "po_id": po_id,
                        "line_number": n,
                        "sku": sp["sku"],
                        "quantity_ordered": qty,
                        "quantity_received": got,
                        "unit_cost": sp["unit_cost"],
                        "created_at": created,
                        "updated_at": received_at or created,
                    }
                )
                if received_at:
                    receipts_rows.append((received_at, wh, sp["sku"], got, number))
            pos.append(
                {
                    "po_id": po_id,
                    "po_number": number,
                    "supplier_id": s["supplier_id"],
                    "warehouse_id": wh,
                    "status": status,
                    "currency": chosen[0]["currency"],
                    "total_amount": money(total),
                    "ordered_at": ordered_at,
                    "expected_on": expected_on,
                    "received_at": received_at,
                    "notes": rng.pick(("Urgent restock", "Black Friday prep", "Reposição mensal", None, None, None)),
                    "created_at": created,
                    "updated_at": updated,
                }
            )
        yield Batch("purchase_orders", pos)
        yield Batch("purchase_order_lines", lines)
        # receipts become movements in time order, applied lazily while orders are generated
        receipts_rows.sort()
        self._receipt_rows = receipts_rows

    def _apply_receipts_until(self, t: datetime) -> None:
        rows = self._receipt_rows
        while self.receipt_pos < len(rows) and rows[self.receipt_pos][0] <= t:
            at, wh, sku, qty, number = rows[self.receipt_pos]
            self._move(wh, sku, qty, "receipt", "purchase_order", number, at)
            self.receipt_pos += 1

    # ------------------------------------------------------------------ orders
    def _order_times(self) -> list[datetime]:
        rng = Rand(self.seed, "order-times")
        days = self.cfg.history_days
        weekday = [1.05, 1.0, 1.0, 1.02, 1.08, 0.86, 0.92]
        bf = {_black_friday(y).date() for y in (self.start.year, self.R.year)}
        weights = []
        for d in range(days):
            day = (self.start + d * D).date()
            w = (1 + 0.6 * d / days) * weekday[day.weekday()]
            if day in bf:
                w *= 5
            elif any(0 < (day - b).days <= 3 for b in bf):
                w *= 2
            elif day.month == 12 and day.day <= 22:
                w *= 1.4
            weights.append(w)
        day_cum = cumulative(weights)
        hour_cum = cumulative(_hour_weights())
        hours = list(range(24))
        day_index = list(range(days))
        out = []
        for _ in range(self.plan.orders):
            d = rng.pick_cum(day_index, day_cum)
            h = rng.pick_cum(hours, hour_cum)
            t = datetime.combine((self.start + d * D).date(), time(h), UTC) + timedelta(seconds=rng.randrange(3600))
            out.append(min(t, self.R - S))
        out.sort()
        return out

    def _pick_customer(self, rng: Rand, t: datetime) -> CustomerInfo:
        eligible = max(1, bisect_right(self.customer_created, t))
        for _ in range(10):
            idx = rng.randrange(max(1, eligible // 10)) if rng.chance(0.3) else rng.randrange(eligible)
            c = self.customers[idx]
            if c.deleted_at is None or c.deleted_at > t:
                return c
        return next(c for c in self.customers if c.deleted_at is None or c.deleted_at > t)

    def _pick_products(self, rng: Rand, t: datetime, currency: str) -> list[commerce.PricedProduct]:
        n = rng.pick(*commerce.ITEM_COUNTS)
        picks: list[commerce.PricedProduct] = []
        seen: set[int] = set()
        for _ in range(n * 5):
            if len(picks) == n:
                break
            p = rng.pick_cum(self.products, self.pop_cum)
            period = p.price_at(currency, t) if p.available_at(t) else None
            if p.product_id in seen or period is None:
                continue
            seen.add(p.product_id)
            picks.append(commerce.PricedProduct(p.product_id, p.sku, p.name, period.price, p.weight_kg))
        if not picks:
            for p in self.products:
                period = p.price_at(currency, t) if p.available_at(t) else None
                if period is not None:
                    picks.append(commerce.PricedProduct(p.product_id, p.sku, p.name, period.price, p.weight_kg))
                    break
        return picks

    def _attempt(self, rng: Rand, created: datetime, details: commerce.PaymentDetails, fail_p: float) -> _Attempt:
        a = _Attempt(created, details)
        m = details.method
        if rng.chance(fail_p):
            expiry = {"pix": 30 * M, "boleto": 3 * D}.get(m, timedelta(seconds=rng.uniform(3, 120)))
            a.failed = created + expiry
            a.reason = {"pix": "pix_expired", "boleto": "boleto_not_paid"}.get(m) or rng.pick(
                ref.PAYMENT_FAILURE_REASONS[:5]
            )
            return a
        auth = {
            "credit_card": timedelta(seconds=rng.uniform(2, 20)),
            "debit_card": timedelta(seconds=rng.uniform(2, 20)),
            "pix": timedelta(seconds=rng.uniform(30, 900)),
            "boleto": timedelta(hours=rng.uniform(4, 72)),
            "paypal": timedelta(seconds=rng.uniform(5, 60)),
            "gift_card": timedelta(seconds=rng.uniform(1, 5)),
        }[m]
        a.authorized = created + auth
        capture = timedelta(minutes=rng.uniform(5, 360)) if m == "credit_card" else timedelta(seconds=rng.uniform(0, 3))
        a.captured = a.authorized + capture
        return a

    def _orders(self) -> Iterator[Batch]:
        times = self._order_times()
        for i, placed_at in enumerate(times, start=1):
            self._apply_receipts_until(placed_at)
            self._order(i, placed_at)
            if i % self.cfg.batch_size == 0:
                yield from self.buf.drain(ORDER_STREAM_TABLES)
        self._apply_receipts_until(self.R)
        yield from self.buf.drain(ORDER_STREAM_TABLES)

    def _order(self, order_id: int, placed_at: datetime) -> None:
        R = self.R
        rng = Rand(self.seed, "order", order_id)
        cust = self._pick_customer(rng, placed_at)
        country, currency = cust.country, cust.currency
        picks = self._pick_products(rng, placed_at, currency)
        lines = commerce.build_lines(rng, picks)
        coupon = commerce.pick_coupon(rng, self.mess, country, placed_at)
        totals = commerce.compute_totals(lines, country, coupon[1] if coupon else None)
        grand = totals.grand_total
        channel = rng.pick([c for c, _ in ref.ORDER_CHANNELS], [w for _, w in ref.ORDER_CHANNELS])
        number = commerce.order_number(order_id, placed_at)

        # --- payments
        details = commerce.payment_details(rng, country, grand)
        attempts = [self._attempt(rng, placed_at + timedelta(seconds=rng.uniform(1, 30)), details, 0.06)]
        cancel_at: datetime | None = None
        cancel_reason: str | None = None
        paid_at: datetime | None = None
        if attempts[0].failed:
            if rng.chance(0.65):
                d2 = commerce.payment_details(rng, country, grand) if rng.chance(0.4) else details
                a2 = self._attempt(rng, attempts[0].failed + timedelta(minutes=rng.uniform(2, 90)), d2, 0.08)
                attempts.append(a2)
                if a2.failed:
                    cancel_at, cancel_reason = a2.failed + timedelta(hours=rng.uniform(1, 48)), "payment_failed"
                else:
                    paid_at = a2.captured
            else:
                cancel_at, cancel_reason = attempts[0].failed + timedelta(hours=rng.uniform(1, 48)), "payment_failed"
        else:
            paid_at = attempts[0].captured

        # --- fulfilment plan (whole lifecycle; cut at R later)
        item_ids = [self.next_id("order_item") for _ in lines]
        shipments: list[_Shipment] = []
        if paid_at is not None:
            alloc_items = [lg.AllocItem(iid, ln.sku, ln.quantity) for iid, ln in zip(item_ids, lines, strict=True)]
            candidates = self.wh_by_country.get(country) or [w["warehouse_id"] for w in self.warehouses]
            plan = lg.allocate(alloc_items, candidates, lambda wh, sku: (wh, sku) in self.carried)
            first_created = paid_at + timedelta(hours=rng.uniform(1, 20))
            for wh, its in plan:
                for it in its:
                    self.carried.add((wh, it.sku))
                created = first_created + timedelta(minutes=rng.uniform(0, 30))
                picking = created + timedelta(hours=rng.uniform(0.5, 6))
                packed = picking + timedelta(hours=rng.uniform(0.2, 3))
                shipped = packed + timedelta(hours=rng.uniform(1, 12))
                level = lg.pick_service_level(rng)
                days = lg.transit_days(rng, level)
                transit = sorted(
                    shipped + timedelta(days=days * rng.uniform(0.1, 0.8)) for _ in range(rng.randrange(1, 4))
                )
                exception = None
                delay = timedelta(0)
                if rng.chance(0.05):
                    exception = transit[-1] + timedelta(hours=rng.uniform(1, 6))
                    delay = D
                ofd = max(transit[-1], exception or transit[-1]) + timedelta(hours=rng.uniform(1, 3)) + delay
                ofd = max(ofd, shipped + timedelta(days=days))
                delivered = ofd + timedelta(hours=rng.uniform(1, 8))
                shipments.append(
                    _Shipment(
                        wh,
                        its,
                        created,
                        picking,
                        packed,
                        shipped,
                        transit,
                        exception,
                        ofd,
                        delivered,
                        lg.pick_carrier(rng, country),
                        level,
                        days,
                    )
                )

        # --- customer cancellation before shipping (3%)
        if cancel_at is None and paid_at is not None and rng.chance(0.03):
            first_ship = min(s.shipped for s in shipments)
            window_end = first_ship - 10 * M
            if window_end > placed_at + 5 * M:
                cancel_at = rng.between(placed_at + 5 * M, window_end)
                cancel_reason = rng.pick(ref.CANCEL_REASONS)
        if cancel_at is not None and cancel_at > R:
            cancel_at = cancel_reason = None  # the cancellation is in the future: it has not happened
        if cancel_at is not None:
            attempts = [a for a in attempts if a.created <= cancel_at]
            shipments = [s for s in shipments if s.created <= cancel_at]
            for s in shipments:
                s.cancelled = cancel_at
            for a in attempts:
                if a.failed is not None and a.failed > cancel_at:  # still open when cancelled
                    a.failed = a.reason = None
                    a.authorized = a.captured = None
                if a.failed is None and (a.captured is None or a.captured > cancel_at):
                    a.voided = cancel_at
                    a.captured = None if a.captured and a.captured > cancel_at else a.captured
                    if a.authorized and a.authorized > cancel_at:
                        a.authorized = None
            if paid_at and paid_at > cancel_at:
                paid_at = None

        # --- refunds
        refunds: list[dict[str, Any]] = []
        winning = next((a for a in attempts if a.captured is not None and a.voided is None), None)
        if cancel_at is not None and winning is not None:
            processed = cancel_at + timedelta(hours=rng.uniform(1, 48))
            refunds.append(
                {
                    "amount": grand,
                    "reason": "cancelled_order",
                    "requested": cancel_at,
                    "decided": cancel_at + 5 * M,
                    "rejected": False,
                    "processed": processed,
                    "full": True,
                    "lines": [],
                    "note": None,
                }
            )
        delivered_all = max((s.delivered for s in shipments), default=None) if shipments and cancel_at is None else None
        if delivered_all is not None and winning is not None and rng.chance(0.04):
            requested = delivered_all + timedelta(days=rng.uniform(1, 20))
            decided = requested + timedelta(days=rng.uniform(1, 3))
            full = rng.chance(0.4) or (len(lines) == 1 and rng.chance(0.5))
            refund_lines = list(range(len(lines))) if full else [rng.randrange(len(lines))]
            amount = grand if full else min(lines[refund_lines[0]].line_total, grand)
            if amount > 0:
                refunds.append(
                    {
                        "amount": amount,
                        "reason": rng.pick(
                            [r for r in ("damaged", "not_as_described", "late_delivery", "changed_mind", "other")]
                        ),
                        "requested": requested,
                        "decided": decided,
                        "rejected": rng.chance(0.12),
                        "processed": decided + timedelta(days=rng.uniform(1, 5)),
                        "full": full,
                        "lines": refund_lines,
                        "note": rng.pick(ref.REFUND_NOTES),
                    }
                )

        # --- cut at R: status of everything as of the reference time
        def le(t: datetime | None) -> bool:
            return t is not None and t <= R

        refunded_total = Decimal("0")
        full_refund_at: datetime | None = None
        for rf in refunds:
            if not rf["rejected"] and le(rf["processed"]):
                refunded_total += rf["amount"]
                if rf["full"] and rf["reason"] != "cancelled_order":
                    full_refund_at = rf["processed"]
        live = [s for s in shipments if le(s.created)]
        active = [s for s in live if s.cancelled is None]
        if le(cancel_at):
            status = "cancelled"
        elif full_refund_at is not None:
            status = "refunded"
        elif active and all(le(s.delivered) for s in active):
            status = "delivered"
        elif any(le(s.shipped) for s in active):
            status = "shipped"
        elif active:
            status = "processing"
        elif le(paid_at):
            status = "paid"
        else:
            status = "pending"
        shipped_times = [s.shipped for s in active if le(s.shipped)]
        delivered_at = max(s.delivered for s in active) if status in ("delivered", "refunded") else None
        milestones = [
            placed_at,
            paid_at,
            min((s.created for s in live), default=None),
            min(shipped_times, default=None),
            delivered_at,
            cancel_at,
            full_refund_at,
        ]
        order_updated = max(t for t in milestones if t is not None and t <= R)
        ship = cust.ship
        notes = rng.pick(ref.ORDER_NOTES) if rng.chance(0.07) else None
        self.buf.add(
            "sales.orders",
            {
                "order_id": order_id,
                "order_number": number,
                "customer_id": cust.customer_id,
                "status": status,
                "channel": channel,
                "currency": currency,
                "subtotal": totals.subtotal,
                "discount_total": totals.discount_total,
                "shipping_total": totals.shipping_total,
                "tax_total": totals.tax_total,
                "grand_total": grand,
                "coupon_code": coupon[0] if coupon else None,
                "shipping_address_id": ship["address_id"],
                "billing_address_id": cust.billing_address_id,
                "ship_to_city": ship["city"],
                "ship_to_state": ship["state_code"],
                "ship_to_postal_code": ship["postal_code"],
                "ship_to_country": ship["country_code"],
                "placed_at": placed_at,
                "paid_at": paid_at if le(paid_at) else None,
                "shipped_at": min(shipped_times, default=None),
                "delivered_at": delivered_at,
                "cancelled_at": cancel_at if le(cancel_at) else None,
                "cancel_reason": cancel_reason if le(cancel_at) else None,
                "notes": self.mess.text(notes, 2),
                "metadata": commerce.order_metadata(rng, channel),
                "created_at": placed_at,
                "updated_at": order_updated,
            },
        )
        for iid, ln in zip(item_ids, lines, strict=True):
            self.buf.add(
                "sales.order_items",
                {
                    "order_item_id": iid,
                    "order_id": order_id,
                    "line_number": ln.line_number,
                    "product_id": ln.product_id,
                    "sku": ln.sku,
                    "product_name": ln.product_name,
                    "quantity": ln.quantity,
                    "unit_price": ln.unit_price,
                    "discount_amount": ln.discount_amount,
                    "line_total": ln.line_total,
                    "created_at": placed_at,
                    "updated_at": placed_at,
                },
            )

        # payments
        winning_id = None
        for n, a in enumerate(attempts, start=1):
            if not le(a.created):
                continue
            pid = self.next_id("payment")
            row = commerce.payment_row(pid, rng.uuid4(), order_id, n, a.details, grand, currency, a.created)
            times: list[Any] = [a.created]
            if le(a.authorized):
                row["authorized_at"] = a.authorized
                row["status"] = "authorized"
                row["provider_reference"] = commerce.provider_reference(rng, a.details.provider)
                times.append(a.authorized)
            if le(a.captured):
                row["captured_at"] = a.captured
                row["status"] = "captured"
                times.append(a.captured)
            if le(a.failed):
                row.update(status="failed", failed_at=a.failed, failure_reason=a.reason)
                times.append(a.failed)
            if le(a.voided):
                row["status"] = "voided"
                times.append(a.voided)
            if a is winning and row["status"] == "captured":
                winning_id = pid
                if refunded_total > 0:
                    row["refunded_amount"] = min(refunded_total, grand)
                    row["status"] = "refunded" if refunded_total >= grand else "partially_refunded"
                    times += [rf["processed"] for rf in refunds if le(rf["processed"]) and not rf["rejected"]]
            row["updated_at"] = max(times)
            self.buf.add("sales.payments", row)

        for rf in refunds:
            if not le(rf["requested"]) or winning_id is None:
                continue
            st, times = "requested", [rf["requested"]]
            processed_at = None
            if le(rf["decided"]):
                st = "rejected" if rf["rejected"] else "approved"
                times.append(rf["decided"])
            if not rf["rejected"] and le(rf["processed"]):
                st, processed_at = "processed", rf["processed"]
                times.append(rf["processed"])
            self.buf.add(
                "sales.refunds",
                {
                    "refund_id": self.next_id("refund"),
                    "order_id": order_id,
                    "payment_id": winning_id,
                    "amount": rf["amount"],
                    "reason": rf["reason"],
                    "status": st,
                    "requested_at": rf["requested"],
                    "processed_at": processed_at,
                    "notes": self.mess.text(rf["note"], 2),
                    "created_at": rf["requested"],
                    "updated_at": max(times),
                },
            )

        # shipments, events and stock
        line_wh: dict[int, int] = {}
        for s in live:
            self._shipment_rows(rng, s, order_id, number, cust, currency)
            for it in s.items:
                line_wh[it.order_item_id] = s.warehouse_id
        for rf in refunds:
            if rf["reason"] in ("damaged", "cancelled_order") or rf["rejected"] or not le(rf["processed"]):
                continue
            for idx in rf["lines"]:
                iid = item_ids[idx]
                if iid in line_wh:
                    self._move(
                        line_wh[iid],
                        lines[idx].sku,
                        lines[idx].quantity,
                        "return",
                        "customer_return",
                        number,
                        rf["processed"],
                        "Customer return",
                    )

    def _shipment_rows(
        self, rng: Rand, s: _Shipment, order_id: int, number: str, cust: CustomerInfo, currency: str
    ) -> None:
        R = self.R
        sid = self.next_id("shipment")
        ship = cust.ship
        events: list[tuple[str, datetime]] = [("created", s.created)]
        if s.cancelled is not None:
            events.append(("cancelled", s.cancelled))
            for name, t in (("picking", s.picking), ("packed", s.packed)):
                if t < s.cancelled:
                    events.append((name, t))
        else:
            events += [("picking", s.picking), ("packed", s.packed), ("shipped", s.shipped)]
            events += [("in_transit", t) for t in s.transit]
            if s.exception:
                events.append(("exception", s.exception))
            events += [("out_for_delivery", s.ofd), ("delivered", s.delivered)]
        events = sorted((e for e in events if e[1] <= R), key=lambda e: e[1])
        status = "created"
        for name, _ in events:
            if name != "exception":
                status = name
        shipped = s.cancelled is None and s.shipped <= R
        weight = sum((self.weights[it.sku] * it.quantity for it in s.items), Decimal("0"))
        self.buf.add(
            "shipments",
            {
                "shipment_id": sid,
                "shipment_number": self.unique_code(lambda: lg.shipment_number(rng)),
                "order_id": order_id,
                "order_number": number,
                "warehouse_id": s.warehouse_id,
                "carrier": s.carrier,
                "service_level": s.level,
                "status": status,
                "tracking_code": lg.tracking_code(rng, s.carrier) if shipped else None,
                "recipient_name": ship["recipient_name"] or cust.full_name,
                "destination_city": self.mess.city(ship["city"].strip()),
                "destination_state": ship["state_code"].upper(),
                "destination_postal_code": ship["postal_code"],
                "destination_country": ship["country_code"],
                "package_count": max(1, min(5, len(s.items) - rng.randrange(0, 2))),
                "weight_kg": max(weight, Decimal("0.010")),
                "shipping_cost": lg.shipping_cost(rng, weight, s.level, currency),
                "currency": currency,
                "items": lg.shipment_items_json(s.items),
                "signature_required": rng.chance(0.1),
                "estimated_delivery_on": (s.shipped + timedelta(days=s.transit_days)).date() if shipped else None,
                "shipped_at": s.shipped if shipped else None,
                "delivered_at": s.delivered if s.cancelled is None and s.delivered <= R else None,
                "created_at": s.created,
                "updated_at": events[-1][1],
            },
        )
        wh = self.warehouses[s.warehouse_id - 1]
        dup = self.mess.hit(0.3)
        for k, (name, t) in enumerate(events):
            loc_city, loc_state = (
                (wh["city"], wh["state_code"])
                if name in ("created", "picking", "packed", "shipped", "cancelled")
                else (ship["city"].strip(), ship["state_code"].upper())
            )
            row = {
                "event_id": self.next_id("event"),
                "shipment_id": sid,
                "event_type": name,
                "event_time": t,
                "location": lg.event_location(rng, self.mess, loc_city, loc_state, wh["country_code"]),
                "description": rng.pick(ref.SHIPMENT_EXCEPTIONS)
                if name == "exception"
                else lg.EVENT_DESCRIPTIONS[name],
                "carrier_payload": lg.carrier_payload(rng, s.carrier, name)
                if name not in ("created", "picking", "packed")
                else None,
                "created_at": t,
                "updated_at": t,
            }
            self.buf.add("shipment_events", row)
            if dup and k == len(events) - 1:  # webhook retry: same event delivered twice
                retry: Row = {**row, "event_id": self.next_id("event")}
                if retry["carrier_payload"] is not None:
                    retry["carrier_payload"] = {**retry["carrier_payload"], "source": "webhook-retry"}
                self.buf.add("shipment_events", retry)
        # stock: reserve until shipped, then ship out of the ledger
        for it in s.items:
            key = (s.warehouse_id, it.sku)
            if s.cancelled is not None:
                continue
            if shipped:
                have = self.balance.get(key, 0)
                if have < it.quantity:
                    fix = it.quantity - have + rng.randrange(5, 30)
                    self._move(
                        s.warehouse_id,
                        it.sku,
                        fix,
                        "adjustment",
                        "cycle_count",
                        None,
                        s.shipped - H,
                        "Cycle count correction",
                    )
                self._move(s.warehouse_id, it.sku, -it.quantity, "shipment", "sales_order", number, s.shipped)
            else:
                self.reserved[key] = self.reserved.get(key, 0) + it.quantity
                self.balance.setdefault(key, 0)

    # ------------------------------------------------------------------ inventory
    def _inventory(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "inventory")
        rows: list[Row] = []
        created = self.start - D
        for key in sorted(self.carried | set(self.balance)):
            wh, sku = key
            expected = self.expected_units.get(sku, 1.0)
            rows.append(
                {
                    "inventory_id": self.next_id("inventory"),
                    "warehouse_id": wh,
                    "sku": sku,
                    "quantity_on_hand": self.balance.get(key, 0),
                    "quantity_reserved": self.reserved.get(key, 0),
                    "reorder_point": max(5, int(expected * 0.05)),
                    "reorder_quantity": max(20, int(expected * 0.2)),
                    "bin_location": f"{rng.pick('ABCDEFGH')}{rng.randrange(1, 40):02d}-{rng.randrange(1, 6)}"
                    if rng.chance(0.9)
                    else None,
                    "last_counted_at": rng.between(self.R - 90 * D, self.R) if rng.chance(0.6) else None,
                    "created_at": created,
                    "updated_at": self.last_move.get(key, created),
                }
            )
        for r in rows:
            if r["last_counted_at"] and r["last_counted_at"] > r["updated_at"]:
                r["updated_at"] = r["last_counted_at"]
        yield Batch("inventory", rows)
