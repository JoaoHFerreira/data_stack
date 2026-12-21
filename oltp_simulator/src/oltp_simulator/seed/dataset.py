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
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from oltp_simulator.config import SUPPORTED_LOCALES, SeedConfig
from oltp_simulator.generators.catalog import CatalogFactory, ProductInfo, category_rows
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.generators.operations import OperationsFactory, po_number
from oltp_simulator.generators.people import PeopleFactory
from oltp_simulator.rng import Rand, cumulative, money
from oltp_simulator.seed.ledger import Batch, IdSequence, Row, RowBuffer, StockLedger, StockMove, UniqueCodes
from oltp_simulator.seed.orders import CustomerInfo, OrderHistory, OrderWorld
from oltp_simulator.seed.plan import SeedPlan

__all__ = ["ORDER_STREAM_TABLES", "Batch", "CustomerInfo", "DatasetGenerator"]

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)

ORDER_STREAM_TABLES = (
    "sales.orders",
    "sales.order_items",
    "sales.payments",
    "sales.refunds",
    "shipments",
    "shipment_events",
    "stock_movements",
)

# quiet nights, lunch bump, evening peak
HOUR_WEIGHTS = (
    0.6, 0.35, 0.2, 0.15, 0.15, 0.25, 0.6, 1.2, 2.0, 2.6, 2.9, 3.1,
    3.4, 3.2, 3.0, 3.0, 3.1, 3.3, 3.8, 4.3, 4.6, 4.4, 3.3, 1.8,
)  # fmt: skip
WEEKDAY_WEIGHTS = (1.05, 1.0, 1.0, 1.02, 1.08, 0.86, 0.92)
FRIDAY = 4
BLACK_FRIDAY_AFTERGLOW_DAYS = 3
DECEMBER = 12
LAST_CHRISTMAS_SHOPPING_DAY = 22
DUPLICATES_START_AFTER = 10
SUPPLIER_PICK_ATTEMPTS = 10
PO_NOTES = ("Urgent restock", "Black Friday prep", "Reposição mensal", None, None, None)


def black_friday(year: int) -> datetime:
    first = datetime(year, 11, 1, tzinfo=UTC)
    fridays = [
        first + timedelta(days=i) for i in range(30) if (first + timedelta(days=i)).weekday() == FRIDAY
    ]
    return fridays[3]


@dataclass(frozen=True)
class PurchaseOrderTimeline:
    created: datetime
    submitted: datetime
    confirmed: datetime
    lead_days: int
    received: datetime
    cancelled: datetime | None

    def status_at(self, reference_time: datetime) -> tuple[str, datetime]:
        if self.cancelled is not None:
            return "cancelled", self.cancelled
        status, updated = "draft", self.created
        for name, moment in (
            ("submitted", self.submitted),
            ("confirmed", self.confirmed),
            ("received", self.received),
        ):
            if moment <= reference_time:
                status, updated = name, moment
        return status, updated

    def ordered_at(self, reference_time: datetime) -> datetime | None:
        if self.cancelled is not None:
            return self.submitted if self.submitted <= self.cancelled else None
        return self.submitted if self.submitted <= reference_time else None

    def expected_on(self, reference_time: datetime) -> date | None:
        if self.cancelled is not None or self.confirmed > reference_time:
            return None
        return (self.confirmed + timedelta(days=self.lead_days)).date()

    def received_at(self, reference_time: datetime) -> datetime | None:
        if self.cancelled is not None or self.received > reference_time:
            return None
        return self.received


class DatasetGenerator:
    def __init__(self, cfg: SeedConfig) -> None:
        self.cfg = cfg
        self.seed = cfg.seed
        self.plan = SeedPlan.from_scale(cfg.scale)
        self.reference_time = cfg.reference_time
        self.start = self.reference_time - timedelta(days=cfg.history_days)
        self.mess = Messifier(Rand(self.seed, "dataset-mess"), cfg.messiness)
        self.buffer = RowBuffer()
        self.ids = IdSequence()
        self.codes = UniqueCodes()
        self.ledger = StockLedger(self.ids, self.buffer)
        self.products: list[ProductInfo] = []
        self.popularity_cum: list[float] = []
        self.customers: list[CustomerInfo] = []
        self.customer_created: list[datetime] = []
        self.warehouses: list[Row] = []
        self.warehouses_by_country: dict[str, list[int]] = {}
        self.expected_units: dict[str, float] = {}
        self.weights: dict[str, Decimal] = {}
        self.suppliers: list[Row] = []
        self.supplier_skus: dict[int, list[Row]] = {}
        self.pending_receipts: list[tuple[datetime, int, str, int, str]] = []
        self.next_receipt = 0

    def batches(self) -> Iterator[Batch]:
        yield from self._catalog()
        yield from self._customers()
        yield from self._operations()
        yield from self._purchase_orders()
        yield from self._orders()
        yield from self._inventory()

    def _catalog(self) -> Iterator[Batch]:
        created = self.start - timedelta(days=1200)
        categories, leaves = category_rows(created)
        yield Batch("sales.categories", categories)
        factory = CatalogFactory(self.seed, self.cfg.messiness, self.reference_time, self.start)
        products, prices, infos, popularity = factory.build(self.plan.products, leaves)
        self.products = infos
        self.weights = {p.sku: p.weight_kg for p in infos}
        self.popularity_cum = cumulative(popularity)
        total = sum(popularity)
        units_per_order = 2.0 * 1.45
        for info, weight in zip(infos, popularity, strict=True):
            self.expected_units[info.sku] = self.plan.orders * units_per_order * weight / total
        yield Batch("sales.products", products)
        yield Batch("sales.product_prices", prices)

    def _signup_times(self, rng: Rand) -> list[datetime]:
        old_start = self.start - timedelta(days=3 * 365)
        times = []
        for _ in range(self.plan.customers):
            if rng.chance(0.6):
                times.append(rng.between(old_start, self.start))
            else:  # growing signups during the window
                fraction = math.sqrt(rng.random())
                times.append(self.start + (self.reference_time - DAY - self.start) * fraction)
        return sorted(times)

    def _customers(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "customers")
        people = PeopleFactory(
            self.seed, "seed", self.cfg.locales, self.cfg.messiness, self.reference_time.date()
        )
        emails: set[str] = set()
        customers: list[Row] = []
        addresses: list[Row] = []
        last_day = self.reference_time - DAY
        for customer_id, created in enumerate(self._signup_times(rng), start=1):
            if customer_id > DUPLICATES_START_AFTER and self.mess.hit(0.2):
                original = customers[rng.randrange(len(customers))]
                row = people.near_duplicate(customer_id, original, created, emails)
            else:
                row = people.customer(customer_id, created, emails)
            self._age_customer(rng, row, created)
            customers.append(row)
            customer_addresses = people.addresses_for(len(addresses) + 1, row, created, last_day)
            addresses.extend(customer_addresses)
            row["updated_at"] = max([row["updated_at"], *(a["created_at"] for a in customer_addresses)])
            self._remember_customer(customer_id, row, created, customer_addresses)
        self.ids.advance_to("address", len(addresses))
        yield Batch("crm.customers", customers)
        yield Batch("crm.addresses", addresses)

    def _age_customer(self, rng: Rand, row: Row, created: datetime) -> None:
        if rng.chance(0.3):
            row["updated_at"] = rng.between(created, self.reference_time)
        if not rng.chance(0.02):
            return
        earliest = created + timedelta(days=30)
        if earliest < self.reference_time - DAY:
            row["deleted_at"] = rng.between(earliest, self.reference_time - DAY)
            row["updated_at"] = max(row["updated_at"], row["deleted_at"])

    def _remember_customer(self, customer_id: int, row: Row, created: datetime, addresses: list[Row]) -> None:
        ship = addresses[0]
        billing = next((a for a in addresses if a["address_type"] == "billing"), ship)
        country, currency = SUPPORTED_LOCALES[row["locale"]]
        self.customers.append(
            CustomerInfo(
                customer_id,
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

    def _operations(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "operations")
        factory = OperationsFactory(self.seed, "seed", self.cfg.messiness)
        created = self.start - timedelta(days=900)
        self.warehouses = factory.warehouses(self.plan.warehouses, created)
        for warehouse in self.warehouses:
            self.warehouses_by_country.setdefault(warehouse["country_code"], []).append(
                warehouse["warehouse_id"]
            )
        yield Batch("warehouses", self.warehouses)
        self.suppliers = [
            factory.supplier(i, rng.between(created, self.start), self.reference_time)
            for i in range(1, self.plan.suppliers + 1)
        ]
        yield Batch("suppliers", self.suppliers)
        yield Batch("supplier_products", self._supplier_catalogue(rng, factory))
        self._open_balances(rng)
        yield from self.buffer.drain(("stock_movements",))

    def _supplier_catalogue(self, rng: Rand, factory: OperationsFactory) -> list[Row]:
        rows: list[Row] = []
        suppliers = self.suppliers
        for product in self.products:
            base_usd = float(product.prices["USD"][-1].list_price)
            chosen = rng.sample(suppliers, k=min(len(suppliers), rng.pick([1, 2, 3], [50, 35, 15])))
            for rank, supplier in enumerate(chosen):
                available = max(supplier["created_at"], product.launched_at - 30 * DAY)
                row = factory.supplier_product(
                    len(rows) + 1, supplier, product.sku, base_usd, rank == 0, available
                )
                rows.append(row)
                self.supplier_skus.setdefault(supplier["supplier_id"], []).append(row)
        return rows

    def _open_balances(self, rng: Rand) -> None:
        share = self._country_share()
        opening_at = self.start - DAY + 6 * HOUR
        for product in self.products:
            for country, warehouse_ids in self.warehouses_by_country.items():
                carried = [wh for wh in warehouse_ids if rng.chance(0.75)] or [rng.pick(warehouse_ids)]
                per_row = self.expected_units[product.sku] * share.get(country, 0.0) / len(carried)
                self._open_balance(rng, product.sku, carried, per_row, opening_at)

    def _open_balance(
        self, rng: Rand, sku: str, warehouse_ids: list[int], per_row: float, opening_at: datetime
    ) -> None:
        for warehouse_id in warehouse_ids:
            self.ledger.carried.add((warehouse_id, sku))
            quantity = 8 + rng.randrange(0, 40) + int(per_row * rng.uniform(0.4, 0.9))
            self.ledger.record(
                StockMove(
                    warehouse_id,
                    sku,
                    quantity,
                    "opening_balance",
                    "initial_load",
                    None,
                    opening_at,
                    "Opening balance",
                )
            )

    def _country_share(self) -> dict[str, float]:
        total = sum(self.cfg.locales.values())
        share: dict[str, float] = {}
        for locale, weight in self.cfg.locales.items():
            country = SUPPORTED_LOCALES[locale][0]
            share[country] = share.get(country, 0.0) + weight / total
        return share

    def _pick_supplier_offer(self, rng: Rand, created: datetime) -> tuple[Row, int, list[Row]] | None:
        with_skus = [s for s in self.suppliers if self.supplier_skus.get(s["supplier_id"])]
        for _ in range(SUPPLIER_PICK_ATTEMPTS):
            supplier = rng.pick(with_skus)
            warehouse_id = rng.pick(self.warehouses)["warehouse_id"]
            offer = [
                sp
                for sp in self.supplier_skus[supplier["supplier_id"]]
                if self.ledger.is_carried(warehouse_id, sp["sku"])
            ]
            active = supplier["deleted_at"] is None or supplier["deleted_at"] > created
            if active and offer:
                return supplier, warehouse_id, offer
        return None

    def _purchase_order_timeline(
        self, rng: Rand, created: datetime, chosen: list[Row]
    ) -> PurchaseOrderTimeline:
        submitted = created + timedelta(hours=rng.uniform(1, 48))
        confirmed = submitted + timedelta(hours=rng.uniform(2, 72))
        lead_days = max(sp["lead_time_days"] for sp in chosen)
        received = confirmed + timedelta(days=lead_days * rng.uniform(0.8, 1.3))
        cancelled = rng.between(created, received) if rng.chance(0.05) else None
        if cancelled and cancelled > self.reference_time:
            cancelled = None
        return PurchaseOrderTimeline(created, submitted, confirmed, lead_days, received, cancelled)

    def _purchase_orders(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "purchase-orders")
        orders: list[Row] = []
        lines: list[Row] = []
        for _ in range(self.plan.purchase_orders):
            created = rng.between(self.start, self.reference_time - HOUR)
            picked = self._pick_supplier_offer(rng, created)
            if picked is None:
                continue
            supplier, warehouse_id, offer = picked
            chosen = rng.sample(offer, k=min(len(offer), rng.randrange(1, 7)))
            timeline = self._purchase_order_timeline(rng, created, chosen)
            orders.append(self._purchase_order(rng, supplier, warehouse_id, chosen, timeline, lines))
        yield Batch("purchase_orders", orders)
        yield Batch("purchase_order_lines", lines)
        # receipts become movements in time order, applied lazily while orders are generated
        self.pending_receipts.sort()

    def _purchase_order(  # noqa: PLR0913, PLR0917 -- appends its lines to the shared list to keep id order
        self,
        rng: Rand,
        supplier: Row,
        warehouse_id: int,
        chosen: list[Row],
        timeline: PurchaseOrderTimeline,
        lines: list[Row],
    ) -> Row:
        reference_time = self.reference_time
        status, updated = timeline.status_at(reference_time)
        received_at = timeline.received_at(reference_time)
        po_id = self.ids.next("po")
        number = self.codes.claim(lambda: po_number(rng))
        total = Decimal("0")
        for line_number, offer in enumerate(chosen, start=1):
            line = self._purchase_order_line(rng, po_id, line_number, offer, timeline.created, received_at)
            total += line["quantity_ordered"] * offer["unit_cost"]
            lines.append(line)
            if received_at:
                self.pending_receipts.append(
                    (received_at, warehouse_id, offer["sku"], line["quantity_received"], number)
                )
        return {
            "po_id": po_id,
            "po_number": number,
            "supplier_id": supplier["supplier_id"],
            "warehouse_id": warehouse_id,
            "status": status,
            "currency": chosen[0]["currency"],
            "total_amount": money(total),
            "ordered_at": timeline.ordered_at(reference_time),
            "expected_on": timeline.expected_on(reference_time),
            "received_at": received_at,
            "notes": rng.pick(PO_NOTES),
            "created_at": timeline.created,
            "updated_at": updated,
        }

    def _purchase_order_line(  # noqa: PLR0913, PLR0917 -- one row of the PO, all columns come from the caller
        self,
        rng: Rand,
        po_id: int,
        line_number: int,
        offer: Row,
        created: datetime,
        received_at: datetime | None,
    ) -> Row:
        multiple = offer["min_order_qty"]
        quantity = max(multiple, int(rng.uniform(20, 200) // multiple * multiple))
        received = self._received_quantity(rng, quantity) if received_at else 0
        return {
            "po_line_id": self.ids.next("po_line"),
            "po_id": po_id,
            "line_number": line_number,
            "sku": offer["sku"],
            "quantity_ordered": quantity,
            "quantity_received": received,
            "unit_cost": offer["unit_cost"],
            "created_at": created,
            "updated_at": received_at or created,
        }

    @staticmethod
    def _received_quantity(rng: Rand, quantity: int) -> int:
        received = quantity if rng.chance(0.85) else int(quantity * rng.uniform(0.8, 0.99))
        return max(received, 1)

    def _apply_receipts_until(self, moment: datetime) -> None:
        receipts = self.pending_receipts
        while self.next_receipt < len(receipts) and receipts[self.next_receipt][0] <= moment:
            received_at, warehouse_id, sku, quantity, number = receipts[self.next_receipt]
            self.ledger.record(
                StockMove(warehouse_id, sku, quantity, "receipt", "purchase_order", number, received_at)
            )
            self.next_receipt += 1

    def _day_weight(self, day_offset: int, black_fridays: set[date]) -> float:
        days = self.cfg.history_days
        day = (self.start + day_offset * DAY).date()
        weight = (1 + 0.6 * day_offset / days) * WEEKDAY_WEIGHTS[day.weekday()]
        if day in black_fridays:
            return weight * 5
        if any(0 < (day - bf).days <= BLACK_FRIDAY_AFTERGLOW_DAYS for bf in black_fridays):
            return weight * 2
        if day.month == DECEMBER and day.day <= LAST_CHRISTMAS_SHOPPING_DAY:
            return weight * 1.4
        return weight

    def _order_times(self) -> list[datetime]:
        rng = Rand(self.seed, "order-times")
        days = self.cfg.history_days
        black_fridays = {black_friday(y).date() for y in (self.start.year, self.reference_time.year)}
        day_cum = cumulative([self._day_weight(d, black_fridays) for d in range(days)])
        hour_cum = cumulative(list(HOUR_WEIGHTS))
        hours = list(range(24))
        day_index = list(range(days))
        times = []
        for _ in range(self.plan.orders):
            day_offset = rng.pick_cum(day_index, day_cum)
            hour = rng.pick_cum(hours, hour_cum)
            moment = datetime.combine((self.start + day_offset * DAY).date(), time(hour), UTC)
            moment += timedelta(seconds=rng.randrange(3600))
            times.append(min(moment, self.reference_time - SECOND))
        return sorted(times)

    def _order_world(self) -> OrderWorld:
        return OrderWorld(
            seed=self.seed,
            reference_time=self.reference_time,
            mess=self.mess,
            ids=self.ids,
            codes=self.codes,
            buffer=self.buffer,
            ledger=self.ledger,
            customers=self.customers,
            customer_created=self.customer_created,
            products=self.products,
            popularity_cum=self.popularity_cum,
            warehouses=self.warehouses,
            warehouses_by_country=self.warehouses_by_country,
            weights=self.weights,
        )

    def _orders(self) -> Iterator[Batch]:
        history = OrderHistory(self._order_world())
        for order_id, placed_at in enumerate(self._order_times(), start=1):
            self._apply_receipts_until(placed_at)
            history.generate(order_id, placed_at)
            if order_id % self.cfg.batch_size == 0:
                yield from self.buffer.drain(ORDER_STREAM_TABLES)
        self._apply_receipts_until(self.reference_time)
        yield from self.buffer.drain(ORDER_STREAM_TABLES)

    def _inventory(self) -> Iterator[Batch]:
        rng = Rand(self.seed, "inventory")
        created = self.start - DAY
        rows = [self._inventory_row(rng, key, created) for key in self.ledger.known_keys()]
        yield Batch("inventory", rows)

    def _inventory_row(self, rng: Rand, key: tuple[int, str], created: datetime) -> Row:
        warehouse_id, sku = key
        expected = self.expected_units.get(sku, 1.0)
        bin_location = (
            f"{rng.pick('ABCDEFGH')}{rng.randrange(1, 40):02d}-{rng.randrange(1, 6)}"
            if rng.chance(0.9)
            else None
        )
        last_counted: Any = (
            rng.between(self.reference_time - 90 * DAY, self.reference_time) if rng.chance(0.6) else None
        )
        updated = self.ledger.last_move.get(key, created)
        if last_counted and last_counted > updated:
            updated = last_counted
        return {
            "inventory_id": self.ids.next("inventory"),
            "warehouse_id": warehouse_id,
            "sku": sku,
            "quantity_on_hand": self.ledger.on_hand(key),
            "quantity_reserved": self.ledger.reserved.get(key, 0),
            "reorder_point": max(5, int(expected * 0.05)),
            "reorder_quantity": max(20, int(expected * 0.2)),
            "bin_location": bin_location,
            "last_counted_at": last_counted,
            "created_at": created,
            "updated_at": updated,
        }
