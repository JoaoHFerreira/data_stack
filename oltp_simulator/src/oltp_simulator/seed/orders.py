"""Order lifecycle simulation for the seed.

Each order's whole lifecycle is planned first (payments, fulfilment, cancellation, refunds),
then cut at ``reference_time``: only what happened before it is emitted, and every status
column is the status as of that instant.

The order of ``Rand`` calls is part of the seed contract: reordering any of them changes the
generated rows, so the planners below keep the original draw sequence.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from oltp_simulator.generators import commerce
from oltp_simulator.generators import logistics as lg
from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.catalog import ProductInfo
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.rng import Rand
from oltp_simulator.seed.ledger import IdSequence, Row, RowBuffer, StockLedger, StockMove, UniqueCodes

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)

FIRST_ATTEMPT_FAILURE_P = 0.06
RETRY_FAILURE_P = 0.08
RETRY_AFTER_FAILURE_P = 0.65
RETRY_WITH_NEW_METHOD_P = 0.4
CUSTOMER_CANCEL_P = 0.03
POST_DELIVERY_REFUND_P = 0.04
CARRIER_EXCEPTION_P = 0.05
ORDER_NOTE_P = 0.07
PICK_ATTEMPTS = 10
DUPLICATE_LAST_EVENT_P = 0.3
CANCEL_REFUND_REASON = "cancelled_order"
REFUND_REASONS = ("damaged", "not_as_described", "late_delivery", "changed_mind", "other")
RESTOCKED_REFUND_EXCLUDED = ("damaged", CANCEL_REFUND_REASON)
WAREHOUSE_EVENTS = ("created", "picking", "packed", "shipped", "cancelled")
EVENTS_WITHOUT_PAYLOAD = ("created", "picking", "packed")


@dataclass
class CustomerInfo:
    customer_id: int
    locale: str
    country: str
    currency: str
    full_name: str
    created_at: datetime
    deleted_at: datetime | None
    ship: Row
    billing_address_id: int

    def is_active_at(self, moment: datetime) -> bool:
        return self.deleted_at is None or self.deleted_at > moment


@dataclass
class PaymentAttempt:
    created: datetime
    details: commerce.PaymentDetails
    authorized: datetime | None = None
    captured: datetime | None = None
    failed: datetime | None = None
    reason: str | None = None
    voided: datetime | None = None

    def cancel_at(self, cancelled: datetime) -> None:
        if self.failed is not None and self.failed > cancelled:
            # still open when the order was cancelled: the failure never happened
            self.failed = self.reason = None
            self.authorized = self.captured = None
        if self.failed is not None or (self.captured is not None and self.captured <= cancelled):
            return
        self.voided = cancelled
        self.captured = None
        if self.authorized and self.authorized > cancelled:
            self.authorized = None

    def is_winning(self) -> bool:
        return self.captured is not None and self.voided is None


@dataclass
class PlannedShipment:
    warehouse_id: int
    items: list[lg.AllocItem]
    created: datetime
    picking: datetime
    packed: datetime
    shipped: datetime
    transit: list[datetime]
    exception: datetime | None
    out_for_delivery: datetime
    delivered: datetime
    carrier: str
    level: str
    transit_days: float
    cancelled: datetime | None = None


@dataclass
class PlannedRefund:
    amount: Decimal
    reason: str
    requested: datetime
    decided: datetime
    rejected: bool
    processed: datetime
    full: bool
    line_indexes: list[int]
    note: str | None


@dataclass
class PaymentOutcome:
    attempts: list[PaymentAttempt]
    paid_at: datetime | None = None
    cancel_at: datetime | None = None
    cancel_reason: str | None = None


@dataclass
class OrderPlan:
    order_id: int
    placed_at: datetime
    number: str
    customer: CustomerInfo
    lines: list[commerce.Line]
    totals: commerce.Totals
    coupon: tuple[str, str] | None
    channel: str
    payment: PaymentOutcome
    item_ids: list[int] = field(default_factory=list)
    shipments: list[PlannedShipment] = field(default_factory=list)
    refunds: list[PlannedRefund] = field(default_factory=list)
    winning: PaymentAttempt | None = None

    @property
    def grand_total(self) -> Decimal:
        return self.totals.grand_total


@dataclass
class OrderWorld:
    """Everything earlier seed phases produced that orders draw from."""

    seed: int
    reference_time: datetime
    mess: Messifier
    ids: IdSequence
    codes: UniqueCodes
    buffer: RowBuffer
    ledger: StockLedger
    customers: list[CustomerInfo]
    customer_created: list[datetime]
    products: list[ProductInfo]
    popularity_cum: list[float]
    warehouses: list[Row]
    warehouses_by_country: dict[str, list[int]]
    weights: dict[str, Decimal]


class PaymentPlanner:
    @staticmethod
    def _authorization_delays(rng: Rand) -> dict[str, timedelta]:
        return {
            "credit_card": timedelta(seconds=rng.uniform(2, 20)),
            "debit_card": timedelta(seconds=rng.uniform(2, 20)),
            "pix": timedelta(seconds=rng.uniform(30, 900)),
            "boleto": timedelta(hours=rng.uniform(4, 72)),
            "paypal": timedelta(seconds=rng.uniform(5, 60)),
            "gift_card": timedelta(seconds=rng.uniform(1, 5)),
        }

    def attempt(
        self, rng: Rand, created: datetime, details: commerce.PaymentDetails, failure_p: float
    ) -> PaymentAttempt:
        attempt = PaymentAttempt(created, details)
        method = details.method
        if rng.chance(failure_p):
            expiry = {"pix": 30 * MINUTE, "boleto": 3 * DAY}.get(
                method, timedelta(seconds=rng.uniform(3, 120))
            )
            attempt.failed = created + expiry
            attempt.reason = {"pix": "pix_expired", "boleto": "boleto_not_paid"}.get(method) or rng.pick(
                ref.PAYMENT_FAILURE_REASONS[:5]
            )
            return attempt
        attempt.authorized = created + self._authorization_delays(rng)[method]
        capture = (
            timedelta(minutes=rng.uniform(5, 360))
            if method == "credit_card"
            else timedelta(seconds=rng.uniform(0, 3))
        )
        attempt.captured = attempt.authorized + capture
        return attempt

    def plan(self, rng: Rand, country: str, grand_total: Decimal, placed_at: datetime) -> PaymentOutcome:
        details = commerce.payment_details(rng, country, grand_total)
        first = self.attempt(
            rng, placed_at + timedelta(seconds=rng.uniform(1, 30)), details, FIRST_ATTEMPT_FAILURE_P
        )
        outcome = PaymentOutcome([first])
        if first.failed is None:
            outcome.paid_at = first.captured
            return outcome
        if not rng.chance(RETRY_AFTER_FAILURE_P):
            self._cancel_for_failure(rng, outcome, first.failed)
            return outcome
        retry_details = (
            commerce.payment_details(rng, country, grand_total)
            if rng.chance(RETRY_WITH_NEW_METHOD_P)
            else details
        )
        retry = self.attempt(
            rng, first.failed + timedelta(minutes=rng.uniform(2, 90)), retry_details, RETRY_FAILURE_P
        )
        outcome.attempts.append(retry)
        if retry.failed is None:
            outcome.paid_at = retry.captured
        else:
            self._cancel_for_failure(rng, outcome, retry.failed)
        return outcome

    @staticmethod
    def _cancel_for_failure(rng: Rand, outcome: PaymentOutcome, failed_at: datetime) -> None:
        outcome.cancel_at = failed_at + timedelta(hours=rng.uniform(1, 48))
        outcome.cancel_reason = "payment_failed"


class ShipmentPlanner:
    def __init__(self, world: OrderWorld) -> None:
        self._world = world

    def plan(self, rng: Rand, order: OrderPlan) -> list[PlannedShipment]:
        paid_at = order.payment.paid_at
        if paid_at is None:
            return []
        ledger = self._world.ledger
        alloc_items = [
            lg.AllocItem(item_id, line.sku, line.quantity)
            for item_id, line in zip(order.item_ids, order.lines, strict=True)
        ]
        candidates = self._world.warehouses_by_country.get(order.customer.country) or [
            w["warehouse_id"] for w in self._world.warehouses
        ]
        allocation = lg.allocate(alloc_items, candidates, ledger.is_carried)
        first_created = paid_at + timedelta(hours=rng.uniform(1, 20))
        shipments = []
        for warehouse_id, items in allocation:
            ledger.carried.update((warehouse_id, item.sku) for item in items)
            shipments.append(self._plan_one(rng, warehouse_id, items, first_created, order.customer.country))
        return shipments

    @staticmethod
    def _plan_one(
        rng: Rand, warehouse_id: int, items: list[lg.AllocItem], first_created: datetime, country: str
    ) -> PlannedShipment:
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
        if rng.chance(CARRIER_EXCEPTION_P):
            exception = transit[-1] + timedelta(hours=rng.uniform(1, 6))
            delay = DAY
        out_for_delivery = (
            max(transit[-1], exception or transit[-1]) + timedelta(hours=rng.uniform(1, 3)) + delay
        )
        out_for_delivery = max(out_for_delivery, shipped + timedelta(days=days))
        delivered = out_for_delivery + timedelta(hours=rng.uniform(1, 8))
        return PlannedShipment(
            warehouse_id,
            items,
            created,
            picking,
            packed,
            shipped,
            transit,
            exception,
            out_for_delivery,
            delivered,
            lg.pick_carrier(rng, country),
            level,
            days,
        )


class CancellationPlanner:
    def __init__(self, reference_time: datetime) -> None:
        self._reference_time = reference_time

    def apply(self, rng: Rand, order: OrderPlan) -> None:
        payment = order.payment
        if payment.cancel_at is None and payment.paid_at is not None and rng.chance(CUSTOMER_CANCEL_P):
            self._customer_cancellation(rng, order)
        if payment.cancel_at is not None and payment.cancel_at > self._reference_time:
            payment.cancel_at = payment.cancel_reason = None  # in the future: it has not happened
        if payment.cancel_at is not None:
            self._cut_at_cancellation(order, payment.cancel_at)

    @staticmethod
    def _customer_cancellation(rng: Rand, order: OrderPlan) -> None:
        window_start = order.placed_at + 5 * MINUTE
        window_end = min(s.shipped for s in order.shipments) - 10 * MINUTE
        if window_end <= window_start:
            return
        order.payment.cancel_at = rng.between(window_start, window_end)
        order.payment.cancel_reason = rng.pick(ref.CANCEL_REASONS)

    @staticmethod
    def _cut_at_cancellation(order: OrderPlan, cancelled: datetime) -> None:
        payment = order.payment
        payment.attempts = [a for a in payment.attempts if a.created <= cancelled]
        order.shipments = [s for s in order.shipments if s.created <= cancelled]
        for shipment in order.shipments:
            shipment.cancelled = cancelled
        for attempt in payment.attempts:
            attempt.cancel_at(cancelled)
        if payment.paid_at and payment.paid_at > cancelled:
            payment.paid_at = None


class RefundPlanner:
    def plan(self, rng: Rand, order: OrderPlan) -> list[PlannedRefund]:
        cancel_at = order.payment.cancel_at
        refunds: list[PlannedRefund] = []
        if order.winning is None:
            return refunds
        if cancel_at is not None:
            refunds.append(self._cancellation_refund(rng, order, cancel_at))
            return refunds
        if order.shipments and rng.chance(POST_DELIVERY_REFUND_P):
            refund = self._post_delivery_refund(rng, order)
            if refund is not None:
                refunds.append(refund)
        return refunds

    @staticmethod
    def _cancellation_refund(rng: Rand, order: OrderPlan, cancel_at: datetime) -> PlannedRefund:
        return PlannedRefund(
            amount=order.grand_total,
            reason=CANCEL_REFUND_REASON,
            requested=cancel_at,
            decided=cancel_at + 5 * MINUTE,
            rejected=False,
            processed=cancel_at + timedelta(hours=rng.uniform(1, 48)),
            full=True,
            line_indexes=[],
            note=None,
        )

    @staticmethod
    def _post_delivery_refund(rng: Rand, order: OrderPlan) -> PlannedRefund | None:
        lines = order.lines
        delivered_all = max(s.delivered for s in order.shipments)
        requested = delivered_all + timedelta(days=rng.uniform(1, 20))
        decided = requested + timedelta(days=rng.uniform(1, 3))
        full = rng.chance(0.4) or (len(lines) == 1 and rng.chance(0.5))
        line_indexes = list(range(len(lines))) if full else [rng.randrange(len(lines))]
        amount = order.grand_total if full else min(lines[line_indexes[0]].line_total, order.grand_total)
        if amount <= 0:
            return None
        return PlannedRefund(
            amount=amount,
            reason=rng.pick(list(REFUND_REASONS)),
            requested=requested,
            decided=decided,
            rejected=rng.chance(0.12),
            processed=decided + timedelta(days=rng.uniform(1, 5)),
            full=full,
            line_indexes=line_indexes,
            note=rng.pick(ref.REFUND_NOTES),
        )


class OrderSnapshot:
    """The order as seen at ``reference_time``."""

    def __init__(self, order: OrderPlan, reference_time: datetime) -> None:
        self.order = order
        self.reference_time = reference_time
        completed = [rf for rf in order.refunds if self.is_completed(rf)]
        self.refunded_total = sum((rf.amount for rf in completed), Decimal("0"))
        full_refunds = [rf.processed for rf in completed if rf.full and rf.reason != CANCEL_REFUND_REASON]
        self.full_refund_at = full_refunds[-1] if full_refunds else None
        self.live = [s for s in order.shipments if self.happened(s.created)]
        self.active = [s for s in self.live if s.cancelled is None]
        self.status = self._status()
        self.shipped_times = [s.shipped for s in self.active if self.happened(s.shipped)]
        self.delivered_at = (
            max(s.delivered for s in self.active) if self.status in ("delivered", "refunded") else None
        )

    def happened(self, moment: datetime | None) -> bool:
        return moment is not None and moment <= self.reference_time

    def is_completed(self, refund: PlannedRefund) -> bool:
        return not refund.rejected and self.happened(refund.processed)

    def _status(self) -> str:
        payment = self.order.payment
        active = self.active
        rules = (
            (self.happened(payment.cancel_at), "cancelled"),
            (self.full_refund_at is not None, "refunded"),
            (bool(active) and all(self.happened(s.delivered) for s in active), "delivered"),
            (any(self.happened(s.shipped) for s in active), "shipped"),
            (bool(active), "processing"),
            (self.happened(payment.paid_at), "paid"),
        )
        return next((status for matched, status in rules if matched), "pending")

    def updated_at(self) -> datetime:
        payment = self.order.payment
        milestones = [
            self.order.placed_at,
            payment.paid_at,
            min((s.created for s in self.live), default=None),
            min(self.shipped_times, default=None),
            self.delivered_at,
            payment.cancel_at,
            self.full_refund_at,
        ]
        return max(t for t in milestones if t is not None and t <= self.reference_time)

    def visible(self, moment: datetime | None) -> datetime | None:
        return moment if self.happened(moment) else None


@dataclass(frozen=True)
class ShipmentDraft:
    shipment: PlannedShipment
    order: OrderPlan
    shipment_id: int
    warehouse: Row
    events: list[tuple[str, datetime]]
    shipped: bool


class ShipmentWriter:
    """Emits one shipment, its carrier events and the stock it reserves or ships."""

    def __init__(self, world: OrderWorld) -> None:
        self._world = world

    def write(self, rng: Rand, shipment: PlannedShipment, order: OrderPlan) -> None:
        world = self._world
        draft = ShipmentDraft(
            shipment=shipment,
            order=order,
            shipment_id=world.ids.next("shipment"),
            warehouse=world.warehouses[shipment.warehouse_id - 1],
            events=self._visible_events(shipment),
            shipped=shipment.cancelled is None and shipment.shipped <= world.reference_time,
        )
        world.buffer.add("shipments", self._shipment_row(rng, draft))
        self._write_events(rng, draft)
        if shipment.cancelled is not None:
            return
        for item in shipment.items:
            if draft.shipped:
                self._ship_out(rng, shipment, item, order.number)
            else:
                world.ledger.reserve((shipment.warehouse_id, item.sku), item.quantity)

    def _visible_events(self, shipment: PlannedShipment) -> list[tuple[str, datetime]]:
        events: list[tuple[str, datetime]] = [("created", shipment.created)]
        if shipment.cancelled is not None:
            events.append(("cancelled", shipment.cancelled))
            events += [
                (name, t)
                for name, t in (("picking", shipment.picking), ("packed", shipment.packed))
                if t < shipment.cancelled
            ]
        else:
            events += [
                ("picking", shipment.picking),
                ("packed", shipment.packed),
                ("shipped", shipment.shipped),
            ]
            events += [("in_transit", t) for t in shipment.transit]
            if shipment.exception:
                events.append(("exception", shipment.exception))
            events += [("out_for_delivery", shipment.out_for_delivery), ("delivered", shipment.delivered)]
        return sorted((e for e in events if e[1] <= self._world.reference_time), key=lambda e: e[1])

    def _shipment_row(self, rng: Rand, draft: ShipmentDraft) -> Row:
        world = self._world
        shipment, order, shipped, events = draft.shipment, draft.order, draft.shipped, draft.events
        ship = order.customer.ship
        currency = order.customer.currency
        status = next((name for name, _ in reversed(events) if name != "exception"), "created")
        weight = sum((world.weights[it.sku] * it.quantity for it in shipment.items), Decimal("0"))
        delivered = shipment.cancelled is None and shipment.delivered <= world.reference_time
        estimated = (shipment.shipped + timedelta(days=shipment.transit_days)).date() if shipped else None
        return {
            "shipment_id": draft.shipment_id,
            "shipment_number": world.codes.claim(lambda: lg.shipment_number(rng)),
            "order_id": order.order_id,
            "order_number": order.number,
            "warehouse_id": shipment.warehouse_id,
            "carrier": shipment.carrier,
            "service_level": shipment.level,
            "status": status,
            "tracking_code": lg.tracking_code(rng, shipment.carrier) if shipped else None,
            "recipient_name": ship["recipient_name"] or order.customer.full_name,
            "destination_city": world.mess.city(ship["city"].strip()),
            "destination_state": ship["state_code"].upper(),
            "destination_postal_code": ship["postal_code"],
            "destination_country": ship["country_code"],
            "package_count": max(1, min(5, len(shipment.items) - rng.randrange(0, 2))),
            "weight_kg": max(weight, Decimal("0.010")),
            "shipping_cost": lg.shipping_cost(rng, weight, shipment.level, currency),
            "currency": currency,
            "items": lg.shipment_items_json(shipment.items),
            "signature_required": rng.chance(0.1),
            "estimated_delivery_on": estimated,
            "shipped_at": shipment.shipped if shipped else None,
            "delivered_at": shipment.delivered if delivered else None,
            "created_at": shipment.created,
            "updated_at": events[-1][1],
        }

    def _write_events(self, rng: Rand, draft: ShipmentDraft) -> None:
        world = self._world
        duplicate_last = world.mess.hit(DUPLICATE_LAST_EVENT_P)
        row: Row = {}
        for name, moment in draft.events:
            row = self._event_row(rng, draft, name, moment)
            world.buffer.add("shipment_events", row)
        if duplicate_last and row:
            # webhook retry: the carrier delivers the same last event twice
            world.buffer.add("shipment_events", self._webhook_retry(row))

    def _event_row(self, rng: Rand, draft: ShipmentDraft, name: str, moment: datetime) -> Row:
        world = self._world
        warehouse = draft.warehouse
        ship = draft.order.customer.ship
        if name in WAREHOUSE_EVENTS:
            city, state = warehouse["city"], warehouse["state_code"]
        else:
            city, state = ship["city"].strip(), ship["state_code"].upper()
        return {
            "event_id": world.ids.next("event"),
            "shipment_id": draft.shipment_id,
            "event_type": name,
            "event_time": moment,
            "location": lg.event_location(rng, world.mess, city, state, warehouse["country_code"]),
            "description": rng.pick(ref.SHIPMENT_EXCEPTIONS)
            if name == "exception"
            else lg.EVENT_DESCRIPTIONS[name],
            "carrier_payload": None
            if name in EVENTS_WITHOUT_PAYLOAD
            else lg.carrier_payload(rng, draft.shipment.carrier, name),
            "created_at": moment,
            "updated_at": moment,
        }

    def _webhook_retry(self, row: Row) -> Row:
        retry: Row = {**row, "event_id": self._world.ids.next("event")}
        if retry["carrier_payload"] is not None:
            retry["carrier_payload"] = {**retry["carrier_payload"], "source": "webhook-retry"}
        return retry

    def _ship_out(self, rng: Rand, shipment: PlannedShipment, item: lg.AllocItem, order_number: str) -> None:
        ledger = self._world.ledger
        on_hand = ledger.on_hand((shipment.warehouse_id, item.sku))
        if on_hand < item.quantity:
            ledger.record(
                StockMove(
                    shipment.warehouse_id,
                    item.sku,
                    item.quantity - on_hand + rng.randrange(5, 30),
                    "adjustment",
                    "cycle_count",
                    None,
                    shipment.shipped - HOUR,
                    "Cycle count correction",
                )
            )
        ledger.record(
            StockMove(
                shipment.warehouse_id,
                item.sku,
                -item.quantity,
                "shipment",
                "sales_order",
                order_number,
                shipment.shipped,
            )
        )


class OrderWriter:
    """Emits order, item, payment and refund rows for one snapshot."""

    def __init__(self, world: OrderWorld) -> None:
        self._world = world

    def write(self, rng: Rand, snapshot: OrderSnapshot) -> None:
        self._write_order(rng, snapshot)
        self._write_items(snapshot.order)
        winning_payment_id = self._write_payments(rng, snapshot)
        if winning_payment_id is not None:
            self._write_refunds(snapshot, winning_payment_id)

    def _write_order(self, rng: Rand, snapshot: OrderSnapshot) -> None:
        order = snapshot.order
        totals = order.totals
        customer = order.customer
        ship = customer.ship
        cancelled = snapshot.happened(order.payment.cancel_at)
        notes = rng.pick(ref.ORDER_NOTES) if rng.chance(ORDER_NOTE_P) else None
        self._world.buffer.add(
            "sales.orders",
            {
                "order_id": order.order_id,
                "order_number": order.number,
                "customer_id": customer.customer_id,
                "status": snapshot.status,
                "channel": order.channel,
                "currency": customer.currency,
                "subtotal": totals.subtotal,
                "discount_total": totals.discount_total,
                "shipping_total": totals.shipping_total,
                "tax_total": totals.tax_total,
                "grand_total": order.grand_total,
                "coupon_code": order.coupon[0] if order.coupon else None,
                "shipping_address_id": ship["address_id"],
                "billing_address_id": customer.billing_address_id,
                "ship_to_city": ship["city"],
                "ship_to_state": ship["state_code"],
                "ship_to_postal_code": ship["postal_code"],
                "ship_to_country": ship["country_code"],
                "placed_at": order.placed_at,
                "paid_at": snapshot.visible(order.payment.paid_at),
                "shipped_at": min(snapshot.shipped_times, default=None),
                "delivered_at": snapshot.delivered_at,
                "cancelled_at": order.payment.cancel_at if cancelled else None,
                "cancel_reason": order.payment.cancel_reason if cancelled else None,
                "notes": self._world.mess.text(notes, 2),
                "metadata": commerce.order_metadata(rng, order.channel),
                "created_at": order.placed_at,
                "updated_at": snapshot.updated_at(),
            },
        )

    def _write_items(self, order: OrderPlan) -> None:
        for item_id, line in zip(order.item_ids, order.lines, strict=True):
            self._world.buffer.add(
                "sales.order_items",
                {
                    "order_item_id": item_id,
                    "order_id": order.order_id,
                    "line_number": line.line_number,
                    "product_id": line.product_id,
                    "sku": line.sku,
                    "product_name": line.product_name,
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "discount_amount": line.discount_amount,
                    "line_total": line.line_total,
                    "created_at": order.placed_at,
                    "updated_at": order.placed_at,
                },
            )

    def _write_payments(self, rng: Rand, snapshot: OrderSnapshot) -> int | None:
        winning_payment_id = None
        for attempt_number, attempt in enumerate(snapshot.order.payment.attempts, start=1):
            if not snapshot.happened(attempt.created):
                continue
            payment_id = self._world.ids.next("payment")
            row = self._payment_row(rng, snapshot, attempt, attempt_number, payment_id)
            if attempt is snapshot.order.winning and row["status"] in (
                "captured",
                "refunded",
                "partially_refunded",
            ):
                winning_payment_id = payment_id
            self._world.buffer.add("sales.payments", row)
        return winning_payment_id

    @staticmethod
    def _payment_row(
        rng: Rand, snapshot: OrderSnapshot, attempt: PaymentAttempt, attempt_number: int, payment_id: int
    ) -> Row:
        order = snapshot.order
        grand_total = order.grand_total
        row = commerce.payment_row(
            payment_id,
            rng.uuid4(),
            order.order_id,
            attempt_number,
            attempt.details,
            grand_total,
            order.customer.currency,
            attempt.created,
        )
        times: list[Any] = [attempt.created]
        if snapshot.happened(attempt.authorized):
            row["authorized_at"] = attempt.authorized
            row["status"] = "authorized"
            row["provider_reference"] = commerce.provider_reference(rng, attempt.details.provider)
            times.append(attempt.authorized)
        if snapshot.happened(attempt.captured):
            row["captured_at"] = attempt.captured
            row["status"] = "captured"
            times.append(attempt.captured)
        if snapshot.happened(attempt.failed):
            row.update(status="failed", failed_at=attempt.failed, failure_reason=attempt.reason)
            times.append(attempt.failed)
        if snapshot.happened(attempt.voided):
            row["status"] = "voided"
            times.append(attempt.voided)
        refunded = snapshot.refunded_total
        if attempt is order.winning and row["status"] == "captured" and refunded > 0:
            row["refunded_amount"] = min(refunded, grand_total)
            row["status"] = "refunded" if refunded >= grand_total else "partially_refunded"
            times += [rf.processed for rf in order.refunds if snapshot.is_completed(rf)]
        row["updated_at"] = max(times)
        return row

    def _write_refunds(self, snapshot: OrderSnapshot, payment_id: int) -> None:
        order = snapshot.order
        for refund in order.refunds:
            if not snapshot.happened(refund.requested):
                continue
            status, times = "requested", [refund.requested]
            processed_at = None
            if snapshot.happened(refund.decided):
                status = "rejected" if refund.rejected else "approved"
                times.append(refund.decided)
            if snapshot.is_completed(refund):
                status, processed_at = "processed", refund.processed
                times.append(refund.processed)
            self._world.buffer.add(
                "sales.refunds",
                {
                    "refund_id": self._world.ids.next("refund"),
                    "order_id": order.order_id,
                    "payment_id": payment_id,
                    "amount": refund.amount,
                    "reason": refund.reason,
                    "status": status,
                    "requested_at": refund.requested,
                    "processed_at": processed_at,
                    "notes": self._world.mess.text(refund.note, 2),
                    "created_at": refund.requested,
                    "updated_at": max(times),
                },
            )


class OrderHistory:
    """Plans, cuts and emits orders one at a time, in ``placed_at`` order."""

    def __init__(self, world: OrderWorld) -> None:
        self._world = world
        self._payments = PaymentPlanner()
        self._shipments = ShipmentPlanner(world)
        self._cancellations = CancellationPlanner(world.reference_time)
        self._refunds = RefundPlanner()
        self._order_writer = OrderWriter(world)
        self._shipment_writer = ShipmentWriter(world)

    def generate(self, order_id: int, placed_at: datetime) -> None:
        world = self._world
        rng = Rand(world.seed, "order", order_id)
        order = self._plan_basket(rng, order_id, placed_at)
        order.item_ids = [world.ids.next("order_item") for _ in order.lines]
        order.shipments = self._shipments.plan(rng, order)
        self._cancellations.apply(rng, order)
        order.winning = next((a for a in order.payment.attempts if a.is_winning()), None)
        order.refunds = self._refunds.plan(rng, order)
        snapshot = OrderSnapshot(order, world.reference_time)
        self._order_writer.write(rng, snapshot)
        for shipment in snapshot.live:
            self._shipment_writer.write(rng, shipment, order)
        self._restock_returns(snapshot)

    def _plan_basket(self, rng: Rand, order_id: int, placed_at: datetime) -> OrderPlan:
        customer = self._pick_customer(rng, placed_at)
        country = customer.country
        picks = self._pick_products(rng, placed_at, customer.currency)
        lines = commerce.build_lines(rng, picks)
        coupon = commerce.pick_coupon(rng, self._world.mess, country, placed_at)
        totals = commerce.compute_totals(lines, country, coupon[1] if coupon else None)
        channel = rng.pick([c for c, _ in ref.ORDER_CHANNELS], [w for _, w in ref.ORDER_CHANNELS])
        number = commerce.order_number(order_id, placed_at)
        payment = self._payments.plan(rng, country, totals.grand_total, placed_at)
        return OrderPlan(order_id, placed_at, number, customer, lines, totals, coupon, channel, payment)

    def _pick_customer(self, rng: Rand, moment: datetime) -> CustomerInfo:
        customers = self._world.customers
        eligible = max(1, bisect_right(self._world.customer_created, moment))
        for _ in range(PICK_ATTEMPTS):
            index = rng.randrange(max(1, eligible // 10)) if rng.chance(0.3) else rng.randrange(eligible)
            if customers[index].is_active_at(moment):
                return customers[index]
        return next(c for c in customers if c.is_active_at(moment))

    def _pick_products(self, rng: Rand, moment: datetime, currency: str) -> list[commerce.PricedProduct]:
        wanted = rng.pick(*commerce.ITEM_COUNTS)
        picks: list[commerce.PricedProduct] = []
        seen: set[int] = set()
        for _ in range(wanted * 5):
            if len(picks) == wanted:
                break
            product = rng.pick_cum(self._world.products, self._world.popularity_cum)
            priced = self._priced(product, moment, currency)
            if product.product_id in seen or priced is None:
                continue
            seen.add(product.product_id)
            picks.append(priced)
        if picks:
            return picks
        candidates = (self._priced(p, moment, currency) for p in self._world.products)
        fallback = next((p for p in candidates if p is not None), None)
        return [] if fallback is None else [fallback]

    @staticmethod
    def _priced(product: ProductInfo, moment: datetime, currency: str) -> commerce.PricedProduct | None:
        period = product.price_at(currency, moment) if product.available_at(moment) else None
        if period is None:
            return None
        return commerce.PricedProduct(
            product.product_id, product.sku, product.name, period.price, product.weight_kg
        )

    def _restock_returns(self, snapshot: OrderSnapshot) -> None:
        order = snapshot.order
        line_warehouse = {item.order_item_id: s.warehouse_id for s in snapshot.live for item in s.items}
        returned = [
            (refund, index)
            for refund in order.refunds
            if refund.reason not in RESTOCKED_REFUND_EXCLUDED and snapshot.is_completed(refund)
            for index in refund.line_indexes
            if order.item_ids[index] in line_warehouse
        ]
        for refund, index in returned:
            line = order.lines[index]
            self._world.ledger.record(
                StockMove(
                    line_warehouse[order.item_ids[index]],
                    line.sku,
                    line.quantity,
                    "return",
                    "customer_return",
                    order.number,
                    refund.processed,
                    "Customer return",
                )
            )
