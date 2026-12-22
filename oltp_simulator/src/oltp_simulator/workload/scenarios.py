"""Workload scenarios: one function = one business transaction.

Each scenario reads/writes through ``ctx`` (which counts operations per table),
raises ``SkipScenarioError`` when it does not apply, and leaves committing to the engine
(MySQL first, then Postgres). Status changes are guarded (``FOR UPDATE`` +
status check), so stale pool entries are skipped instead of corrupting data.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from oltp_simulator.config import SUPPORTED_LOCALES
from oltp_simulator.generators import commerce
from oltp_simulator.generators import logistics as lg
from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.catalog import round_price
from oltp_simulator.rng import cumulative, zipf_weights
from oltp_simulator.workload.context import Context, SkipScenarioError

NOW_MY = "CURRENT_TIMESTAMP(6)"
MAX_PAYMENT_ATTEMPTS = 3
MIN_LINES_TO_DROP_ONE = 2
MIN_ACTIVE_PRODUCTS = 20
EVENTS_WITHOUT_PAYLOAD = ("created", "picking", "packed")


@dataclass(frozen=True)
class StockChange:
    warehouse_id: int
    sku: str
    quantity: int
    movement_type: str
    reference_type: str
    reference_code: str | None = None
    note: str | None = None
    reserved_delta: int = 0


@dataclass(frozen=True)
class EventPlace:
    city: str
    state: str
    country: str


@dataclass(frozen=True)
class Scenario:
    name: str
    fn: Callable[[Context], None]
    description: str


SCENARIOS: dict[str, Scenario] = {}


def scenario(description: str) -> Callable[[Callable[[Context], None]], Callable[[Context], None]]:
    def deco(fn: Callable[[Context], None]) -> Callable[[Context], None]:
        SCENARIOS[fn.__name__] = Scenario(fn.__name__, fn, description)
        return fn

    return deco


def _insert_customer(ctx: Context) -> tuple[int, str]:
    """New customer + 1-2 addresses. Returns (customer_id, locale)."""
    row = None
    for _ in range(5):
        cid = ctx.pg_one("SELECT nextval(pg_get_serial_sequence('crm.customers', 'customer_id')), now()")
        candidate = ctx.people.customer(cid[0], cid[1])
        if not ctx.pg_one("SELECT 1 FROM crm.customers WHERE email = %s", (candidate["email"],)):
            row = candidate
            break
    if row is None:
        raise SkipScenarioError("could not find a free e-mail")
    cols = [c for c in row if c not in ("created_at", "updated_at")]
    vals = [json.dumps(row[c]) if c == "preferences" else row[c] for c in cols]
    ctx.pg_exec(
        f"INSERT INTO crm.customers ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
        vals,
        "crm.customers",
        "insert",
    )
    for a in ctx.people.addresses_for(0, row, row["created_at"], row["created_at"])[:2]:
        _insert_address(ctx, a)
    ctx.pools["deletable_customers"].add(row["customer_id"])
    return row["customer_id"], row["locale"]


def _insert_address(ctx: Context, a: dict[str, object]) -> int:
    cols = [c for c in a if c not in ("address_id", "created_at", "updated_at")]
    cur = ctx.pg_exec(
        f"INSERT INTO crm.addresses ({', '.join(cols)}) "
        f"VALUES ({', '.join(['%s'] * len(cols))}) "
        "RETURNING address_id",
        [a[c] for c in cols],
        "crm.addresses",
        "insert",
    )
    return int(cur.fetchone()[0])


def _customer(ctx: Context) -> tuple[int, str]:
    lo = ctx.random_id("customers")
    row = ctx.pg_one(
        "SELECT customer_id, locale FROM crm.customers "
        "WHERE deleted_at IS NULL AND customer_id >= %s "
        "ORDER BY customer_id LIMIT 1",
        (lo,),
    )
    row = row or ctx.pg_one(
        "SELECT customer_id, locale FROM crm.customers WHERE deleted_at IS NULL ORDER BY customer_id LIMIT 1"
    )
    if row is None:
        raise SkipScenarioError("no customers")
    return row[0], row[1]


def _lines_from_db(ctx: Context, order_id: int) -> list[tuple[int, commerce.Line]]:
    rows = ctx.pg_all(
        "SELECT oi.order_item_id, oi.line_number, oi.product_id, oi.sku, oi.product_name, oi.quantity, "
        "oi.unit_price, oi.discount_amount, p.unit_weight_kg "
        "FROM sales.order_items oi "
        "JOIN sales.products p USING (product_id) "
        "WHERE oi.order_id = %s ORDER BY oi.line_number",
        (order_id,),
    )
    return [(r[0], commerce.Line(r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8])) for r in rows]


def _canonical_coupon(code: str | None) -> str | None:
    if not code:
        return None
    c = code.strip().upper()
    return c if c in ref.COUPONS else None


def _release_or_ship(ctx: Context, wh: int, items: list[dict[str, object]], ship: bool, number: str) -> None:
    for it in items:
        sku, qty = str(it["sku"]), int(it["quantity"])  # type: ignore[call-overload]
        if not ship:
            ctx.my_exec(
                "UPDATE inventory "
                "SET quantity_reserved = GREATEST(quantity_reserved - %s, 0) "
                "WHERE warehouse_id = %s AND sku = %s",
                (qty, wh, sku),
                "inventory",
                "update",
            )
            continue
        row = ctx.my_one(
            "SELECT quantity_on_hand FROM inventory WHERE warehouse_id = %s AND sku = %s FOR UPDATE",
            (wh, sku),
        )
        if row[0] < qty:  # shortage: cycle-count correction first, like real WMS teams do
            fix = qty - row[0] + ctx.rng.randrange(5, 30)
            _movement(
                ctx, StockChange(wh, sku, fix, "adjustment", "cycle_count", note="Cycle count correction")
            )
        _movement(ctx, StockChange(wh, sku, -qty, "shipment", "sales_order", number, reserved_delta=-qty))


def _movement(ctx: Context, change: StockChange) -> None:
    wh, sku, qty, reserved = change.warehouse_id, change.sku, change.quantity, change.reserved_delta
    ctx.my_exec(
        "INSERT INTO stock_movements (warehouse_id, sku, movement_type, quantity, reference_type, "
        "reference_code, note, occurred_at) "
        f"VALUES (%s, %s, %s, %s, %s, %s, %s, {NOW_MY})",
        (wh, sku, change.movement_type, qty, change.reference_type, change.reference_code, change.note),
        "stock_movements",
        "insert",
    )
    cur = ctx.my_exec(
        "UPDATE inventory "
        "SET quantity_on_hand = quantity_on_hand + %s, quantity_reserved = quantity_reserved + %s "
        "WHERE warehouse_id = %s AND sku = %s",
        (qty, reserved, wh, sku),
        "inventory",
        "update",
    )
    if cur.rowcount == 0:  # first stock of this SKU in this warehouse (only positive movements get here)
        ctx.my_exec(
            "INSERT INTO inventory (warehouse_id, sku, quantity_on_hand, quantity_reserved) "
            "VALUES (%s, %s, %s, %s)",
            (wh, sku, qty, max(reserved, 0)),
            "inventory",
            "insert",
        )


def _event(ctx: Context, sid: int, event_type: str, place: EventPlace, carrier: str) -> None:
    payload = (
        None if event_type in EVENTS_WITHOUT_PAYLOAD else lg.carrier_payload(ctx.rng, carrier, event_type)
    )
    desc = (
        ctx.rng.pick(ref.SHIPMENT_EXCEPTIONS)
        if event_type == "exception"
        else lg.EVENT_DESCRIPTIONS[event_type]
    )
    params = (
        sid,
        event_type,
        lg.event_location(ctx.rng, ctx.mess, place.city, place.state, place.country),
        desc,
        json.dumps(payload) if payload else None,
    )
    event = ctx.my_exec(
        "INSERT INTO shipment_events (shipment_id, event_type, event_time, location, description, "
        "carrier_payload) "
        f"VALUES (%s, %s, {NOW_MY}, %s, %s, %s)",
        params,
        "shipment_events",
        "insert",
    )
    if ctx.mess.hit(0.2):
        # Carrier webhook retry: the same event, so the same event_time; only event_id is new.
        ctx.my_exec(
            "INSERT INTO shipment_events (shipment_id, event_type, event_time, location, description, "
            "carrier_payload) "
            "SELECT shipment_id, event_type, event_time, location, description, carrier_payload "
            "FROM shipment_events WHERE event_id = %s",
            (event.lastrowid,),
            "shipment_events",
            "insert",
        )


@scenario("Customer places an order: orders + order_items + a pending payment (10% as a new guest customer)")
def new_order(ctx: Context) -> None:
    rng = ctx.rng
    cid, locale = _insert_customer(ctx) if rng.chance(0.1) else _customer(ctx)
    country, currency = SUPPORTED_LOCALES[locale]
    addrs = ctx.pg_all(
        "SELECT address_id, address_type, city, state_code, postal_code, country_code "
        "FROM crm.addresses WHERE customer_id = %s "
        "ORDER BY is_default DESC, address_id",
        (cid,),
    )
    ship = next((a for a in addrs if a[1] == "shipping"), addrs[0] if addrs else None)
    if ship is None:
        raise SkipScenarioError("customer without address")
    bill = next((a for a in addrs if a[1] == "billing"), ship)
    lines = commerce.build_lines(rng, ctx.pick_products(currency, rng.pick(*commerce.ITEM_COUNTS)))
    oid, now = ctx.pg_one("SELECT nextval(pg_get_serial_sequence('sales.orders', 'order_id')), now()")
    coupon = commerce.pick_coupon(rng, ctx.mess, country, now)
    t = commerce.compute_totals(lines, country, coupon[1] if coupon else None)
    channel = rng.pick([c for c, _ in ref.ORDER_CHANNELS], [w for _, w in ref.ORDER_CHANNELS])
    ctx.pg_exec(
        "INSERT INTO sales.orders (order_id, order_number, customer_id, status, channel, currency, "
        "subtotal, discount_total, shipping_total, tax_total, grand_total, coupon_code, "
        "shipping_address_id, billing_address_id, ship_to_city, ship_to_state, ship_to_postal_code, "
        "ship_to_country, placed_at, notes, metadata) "
        "VALUES (%s, %s, %s, 'pending', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), "
        "%s, %s)",
        (
            oid,
            commerce.order_number(oid, now),
            cid,
            channel,
            currency,
            t.subtotal,
            t.discount_total,
            t.shipping_total,
            t.tax_total,
            t.grand_total,
            coupon[0] if coupon else None,
            ship[0],
            bill[0],
            ship[2],
            ship[3],
            ship[4],
            ship[5],
            ctx.mess.text(rng.pick(ref.ORDER_NOTES), 2) if rng.chance(0.07) else None,
            json.dumps(commerce.order_metadata(rng, channel)),
        ),
        "sales.orders",
        "insert",
    )
    ctx.pg_many(
        "INSERT INTO sales.order_items (order_id, line_number, product_id, sku, product_name, quantity, "
        "unit_price, discount_amount, line_total) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        [
            (
                oid,
                ln.line_number,
                ln.product_id,
                ln.sku,
                ln.product_name,
                ln.quantity,
                ln.unit_price,
                ln.discount_amount,
                ln.line_total,
            )
            for ln in lines
        ],
        "sales.order_items",
        "insert",
    )
    d = commerce.payment_details(rng, country, t.grand_total)
    pid = ctx.pg_exec(
        "INSERT INTO sales.payments (payment_uuid, order_id, attempt, method, status, amount, currency, "
        "installments, provider, card_brand, card_last4) "
        "VALUES (%s, %s, 1, %s, 'pending', %s, %s, %s, %s, %s, %s) "
        "RETURNING payment_id",
        (
            rng.uuid4(),
            oid,
            d.method,
            t.grand_total,
            currency,
            d.installments,
            d.provider,
            d.card_brand,
            d.card_last4,
        ),
        "sales.payments",
        "insert",
    ).fetchone()[0]
    ctx.pools["pending_payments"].add(pid)
    ctx.pools["cancellable_orders"].add(oid)
    ctx.pools["editable_orders"].add(oid)
    ctx.pools["deletable_customers"].discard(cid)


@scenario("Payment moves on: pending -> authorized/failed, authorized -> captured (order becomes paid)")
def payment_progress(ctx: Context) -> None:
    pid = ctx.pools["pending_payments"].take(ctx.rng)
    row = ctx.pg_one(
        "SELECT p.order_id, p.status, p.method, p.attempt, p.amount, p.currency, p.provider, o.status, "
        "c.country_code "
        "FROM sales.payments p JOIN sales.orders o USING (order_id) "
        "JOIN crm.customers c USING (customer_id) "
        "WHERE p.payment_id = %s FOR UPDATE OF p, o",
        (pid,),
    )
    if row is None or row[1] not in ("pending", "authorized") or row[7] != "pending":
        raise SkipScenarioError("payment no longer open")
    order_id, status, method, attempt, amount, currency, provider, _, country = row
    payment = OpenPayment(pid, order_id, status, method, attempt, amount, currency, provider, country)
    if payment.status == "pending":
        captured = _authorize_or_fail(ctx, payment)
    else:
        ctx.pg_exec(
            "UPDATE sales.payments SET status = 'captured', captured_at = now() WHERE payment_id = %s",
            (pid,),
            "sales.payments",
            "update",
        )
        captured = True
    if not captured:
        return
    ctx.pg_exec(
        "UPDATE sales.orders SET status = 'paid', paid_at = now() WHERE order_id = %s AND status = 'pending'",
        (payment.order_id,),
        "sales.orders",
        "update",
    )
    ctx.pools["paid_orders"].add(payment.order_id)


@dataclass(frozen=True)
class OpenPayment:
    payment_id: int
    order_id: int
    status: str
    method: str
    attempt: int
    amount: Decimal
    currency: str
    provider: str
    country: str


def _authorize_or_fail(ctx: Context, payment: OpenPayment) -> bool:
    """Moves a pending payment on; True when it was captured right away."""
    rng = ctx.rng
    if rng.chance(0.07):
        _fail_payment(ctx, payment)
        return False
    capture_now = payment.method != "credit_card"
    ctx.pg_exec(
        "UPDATE sales.payments "
        "SET status = %s, authorized_at = now(), captured_at = CASE WHEN %s THEN now() END, "
        "provider_reference = %s "
        "WHERE payment_id = %s",
        (
            "captured" if capture_now else "authorized",
            capture_now,
            commerce.provider_reference(rng, payment.provider),
            payment.payment_id,
        ),
        "sales.payments",
        "update",
    )
    if not capture_now:
        ctx.pools["pending_payments"].add(payment.payment_id)
    return capture_now


def _fail_payment(ctx: Context, payment: OpenPayment) -> None:
    rng = ctx.rng
    reason = {"pix": "pix_expired", "boleto": "boleto_not_paid"}.get(payment.method) or rng.pick(
        ref.PAYMENT_FAILURE_REASONS[:5]
    )
    ctx.pg_exec(
        "UPDATE sales.payments "
        "SET status = 'failed', failed_at = now(), failure_reason = %s "
        "WHERE payment_id = %s",
        (reason, payment.payment_id),
        "sales.payments",
        "update",
    )
    if payment.attempt < MAX_PAYMENT_ATTEMPTS and rng.chance(0.6):
        _retry_payment(ctx, payment)
        return
    ctx.pg_exec(
        "UPDATE sales.orders "
        "SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'payment_failed' "
        "WHERE order_id = %s",
        (payment.order_id,),
        "sales.orders",
        "update",
    )


def _retry_payment(ctx: Context, payment: OpenPayment) -> None:
    rng = ctx.rng
    details = commerce.payment_details(rng, payment.country, payment.amount)
    new = ctx.pg_exec(
        "INSERT INTO sales.payments (payment_uuid, order_id, attempt, method, status, amount, currency, "
        "installments, provider, card_brand, card_last4) "
        "VALUES (%s, %s, %s, %s, 'pending', %s, %s, %s, %s, %s, %s) "
        "RETURNING payment_id",
        (
            rng.uuid4(),
            payment.order_id,
            payment.attempt + 1,
            details.method,
            payment.amount,
            payment.currency,
            details.installments,
            details.provider,
            details.card_brand,
            details.card_last4,
        ),
        "sales.payments",
        "insert",
    ).fetchone()[0]
    ctx.pools["pending_payments"].add(new)


@scenario("Pending order edited: an item is removed (hard DELETE) or its quantity changes; totals recomputed")
def edit_order(ctx: Context) -> None:
    rng = ctx.rng
    oid = ctx.pools["editable_orders"].take(rng)
    o = ctx.pg_one(
        "SELECT status, ship_to_country, coupon_code FROM sales.orders WHERE order_id = %s FOR UPDATE", (oid,)
    )
    if o is None or o[0] != "pending":
        raise SkipScenarioError("order not pending")
    if ctx.pg_one(
        "SELECT 1 FROM sales.payments WHERE order_id = %s AND status NOT IN ('pending', 'failed')", (oid,)
    ):
        raise SkipScenarioError("payment already authorized")
    rows = _lines_from_db(ctx, oid)
    if len(rows) >= MIN_LINES_TO_DROP_ONE and rng.chance(0.6):
        item_id, _ = rows.pop()
        ctx.pg_exec(
            "DELETE FROM sales.order_items WHERE order_item_id = %s",
            (item_id,),
            "sales.order_items",
            "delete",
        )
    else:
        item_id, ln = rows[rng.randrange(len(rows))]
        ln.quantity = max(1, ln.quantity + rng.pick([-1, 1, 2]))
        ln.discount_amount = (
            commerce.money(ln.unit_price * ln.quantity * Decimal("0.05"))
            if ln.quantity >= commerce.MULTI_BUY_MIN_QUANTITY
            else commerce.ZERO
        )
        ctx.pg_exec(
            "UPDATE sales.order_items "
            "SET quantity = %s, discount_amount = %s, line_total = %s "
            "WHERE order_item_id = %s",
            (ln.quantity, ln.discount_amount, ln.line_total, item_id),
            "sales.order_items",
            "update",
        )
    t = commerce.compute_totals([ln for _, ln in rows], o[1], _canonical_coupon(o[2]))
    ctx.pg_exec(
        "UPDATE sales.orders "
        "SET subtotal = %s, discount_total = %s, shipping_total = %s, tax_total = %s, grand_total = %s "
        "WHERE order_id = %s",
        (t.subtotal, t.discount_total, t.shipping_total, t.tax_total, t.grand_total, oid),
        "sales.orders",
        "update",
    )
    ctx.pg_exec(
        "UPDATE sales.payments SET amount = %s WHERE order_id = %s AND status = 'pending'",
        (t.grand_total, oid),
        "sales.payments",
        "update",
    )
    ctx.pools["editable_orders"].add(oid)


@scenario(
    "Order cancelled before shipping: payments voided/refunded, pre-ship shipments cancelled, stock released"
)
def cancel_order(ctx: Context) -> None:
    rng = ctx.rng
    oid = ctx.pools["cancellable_orders"].take(rng)
    o = ctx.pg_one("SELECT status FROM sales.orders WHERE order_id = %s FOR UPDATE", (oid,))
    if o is None or o[0] not in ("pending", "paid", "processing"):
        raise SkipScenarioError("order not cancellable")
    ships = ctx.my_all(
        "SELECT shipment_id, status, warehouse_id, items, destination_city, destination_state, "
        "destination_country, carrier "
        "FROM shipments WHERE order_id = %s FOR UPDATE",
        (oid,),
    )
    if any(s[1] in lg.SHIPPED_OR_LATER for s in ships):
        raise SkipScenarioError("already shipped")
    for sid, status, wh, items, city, state, country, carrier in ships:
        if status == "cancelled":
            continue
        ctx.my_exec(
            "UPDATE shipments SET status = 'cancelled' WHERE shipment_id = %s", (sid,), "shipments", "update"
        )
        w = ctx.warehouses.get(wh, {"city": city, "state_code": state})
        _event(ctx, sid, "cancelled", EventPlace(w["city"], w["state_code"], country), carrier)
        _release_or_ship(ctx, wh, json.loads(items), False, "")
    ctx.pg_exec(
        "UPDATE sales.orders "
        "SET status = 'cancelled', cancelled_at = now(), cancel_reason = %s "
        "WHERE order_id = %s",
        (rng.pick(ref.CANCEL_REASONS), oid),
        "sales.orders",
        "update",
    )
    for pid, status, amount in ctx.pg_all(
        "SELECT payment_id, status, amount FROM sales.payments "
        "WHERE order_id = %s ORDER BY payment_id FOR UPDATE",
        (oid,),
    ):
        if status in ("pending", "authorized"):
            ctx.pg_exec(
                "UPDATE sales.payments SET status = 'voided' WHERE payment_id = %s",
                (pid,),
                "sales.payments",
                "update",
            )
        elif status == "captured":
            ctx.pg_exec(
                "INSERT INTO sales.refunds (order_id, payment_id, amount, reason, status, requested_at, "
                "processed_at) "
                "VALUES (%s, %s, %s, 'cancelled_order', 'processed', now(), now())",
                (oid, pid, amount),
                "sales.refunds",
                "insert",
            )
            ctx.pg_exec(
                "UPDATE sales.payments "
                "SET status = 'refunded', refunded_amount = amount "
                "WHERE payment_id = %s",
                (pid,),
                "sales.payments",
                "update",
            )


def _one_line_amount(ctx: Context, rows: list[tuple[int, commerce.Line]], grand_total: Decimal) -> Decimal:
    line = rows[ctx.rng.randrange(len(rows))][1]
    return min(line.line_total, grand_total)


@scenario("Customer asks for a refund on a delivered order (full or one line)")
def refund_request(ctx: Context) -> None:
    rng = ctx.rng
    oid = ctx.pools["delivered_orders"].take(rng)
    o = ctx.pg_one("SELECT status, grand_total FROM sales.orders WHERE order_id = %s FOR UPDATE", (oid,))
    if (
        o is None
        or o[0] != "delivered"
        or ctx.pg_one("SELECT 1 FROM sales.refunds WHERE order_id = %s", (oid,))
    ):
        raise SkipScenarioError("not refundable")
    pay = ctx.pg_one(
        "SELECT payment_id FROM sales.payments "
        "WHERE order_id = %s AND status = 'captured' "
        "ORDER BY payment_id LIMIT 1",
        (oid,),
    )
    if pay is None:
        raise SkipScenarioError("no captured payment")
    rows = _lines_from_db(ctx, oid)
    grand_total = o[1]
    amount = grand_total if rng.chance(0.4) else _one_line_amount(ctx, rows, grand_total)
    if amount <= 0:
        raise SkipScenarioError("nothing to refund")
    reason = rng.pick(("damaged", "not_as_described", "late_delivery", "changed_mind", "other"))
    notes = ctx.mess.text(rng.pick(ref.REFUND_NOTES), 2)
    cur = ctx.pg_exec(
        "INSERT INTO sales.refunds (order_id, payment_id, amount, reason, status, requested_at, notes) "
        "VALUES (%s, %s, %s, %s, 'requested', now(), %s) "
        "RETURNING refund_id",
        (oid, pay[0], amount, reason, notes),
        "sales.refunds",
        "insert",
    )
    ctx.pools["open_refunds"].add(cur.fetchone()[0])


@scenario("Refund moves on: requested -> approved/rejected -> processed (payment, order and returned stock)")
def refund_progress(ctx: Context) -> None:
    rng = ctx.rng
    rid = ctx.pools["open_refunds"].take(rng)
    r = ctx.pg_one(
        "SELECT r.status, r.amount, r.reason, r.payment_id, r.order_id, o.grand_total, o.order_number, "
        "o.status "
        "FROM sales.refunds r JOIN sales.orders o USING (order_id) "
        "WHERE r.refund_id = %s FOR UPDATE OF r, o",
        (rid,),
    )
    if r is None or r[0] not in ("requested", "approved"):
        raise SkipScenarioError("refund closed")
    status, amount, reason, pid, oid, grand, number, ostatus = r
    if status == "requested":
        new = "rejected" if rng.chance(0.12) else "approved"
        ctx.pg_exec(
            "UPDATE sales.refunds SET status = %s WHERE refund_id = %s", (new, rid), "sales.refunds", "update"
        )
        if new == "approved":
            ctx.pools["open_refunds"].add(rid)
        return
    ctx.pg_exec(
        "UPDATE sales.refunds SET status = 'processed', processed_at = now() WHERE refund_id = %s",
        (rid,),
        "sales.refunds",
        "update",
    )
    ctx.pg_exec(
        "UPDATE sales.payments "
        "SET refunded_amount = LEAST(amount, refunded_amount + %s), "
        "status = CASE WHEN refunded_amount + %s >= amount THEN 'refunded' ELSE 'partially_refunded' "
        "END::sales.payment_status "
        "WHERE payment_id = %s",
        (amount, amount, pid),
        "sales.payments",
        "update",
    )
    full = amount >= grand
    if full and ostatus == "delivered":
        ctx.pg_exec(
            "UPDATE sales.orders SET status = 'refunded' WHERE order_id = %s",
            (oid,),
            "sales.orders",
            "update",
        )
    if reason != "damaged":
        _restock_returned_items(ctx, oid, number, amount, full)


def _restock_returned_items(ctx: Context, oid: int, number: str, amount: Decimal, full: bool) -> None:
    lines = _lines_from_db(ctx, oid)
    if full:
        returned = {iid for iid, _ in lines}
    else:
        returned = {next((iid for iid, ln in lines if ln.line_total == amount), -1)}
    delivered = ctx.my_all(
        "SELECT shipment_id, warehouse_id, items FROM shipments "
        "WHERE order_id = %s AND status = 'delivered' "
        "ORDER BY shipment_id",
        (oid,),
    )
    items = [(wh, it) for _, wh, shipment_items in delivered for it in json.loads(shipment_items)]
    for wh, it in items:
        if it["order_item_id"] in returned:
            change = StockChange(
                wh, it["sku"], int(it["quantity"]), "return", "customer_return", number, "Customer return"
            )
            _movement(ctx, change)


@scenario("Price change: the current price row is closed (valid_to) and a new one opened (SCD2)")
def price_change(ctx: Context) -> None:
    rng = ctx.rng
    if not ctx.catalog:
        raise SkipScenarioError("empty catalogue")
    entry = ctx.catalog[rng.randrange(len(ctx.catalog))]
    currency = rng.pick(("BRL", "USD"))
    cur = ctx.pg_one(
        "SELECT price_id, list_price, sale_price "
        "FROM sales.product_prices "
        "WHERE product_id = %s AND currency = %s AND valid_to IS NULL "
        "FOR UPDATE",
        (entry.product_id, currency),
    )
    if cur is None:
        raise SkipScenarioError("no current price")
    price_id, list_price, sale = cur
    list_price, sale = _next_price(ctx, currency, list_price, sale)
    switched = ctx.pg_exec(
        "UPDATE sales.product_prices "
        "SET valid_to = GREATEST(now(), valid_from + interval '1 ms') "
        "WHERE price_id = %s RETURNING valid_to",
        (price_id,),
        "sales.product_prices",
        "update",
    )
    valid_from = switched.fetchone()[0]
    ctx.pg_exec(
        "INSERT INTO sales.product_prices (product_id, currency, list_price, sale_price, valid_from) "
        "VALUES (%s, %s, %s, %s, %s)",
        (entry.product_id, currency, list_price, sale, valid_from),
        "sales.product_prices",
        "insert",
    )
    entry.prices[currency] = sale if sale is not None else list_price


REPRICE_SHARE = 0.6
START_SALE_SHARE = 0.9


def _next_price(
    ctx: Context, currency: str, list_price: Decimal, sale: Decimal | None
) -> tuple[Decimal, Decimal | None]:
    """60% reprice, 30% start a sale, 10% end the sale (or reprice when there is none)."""
    rng = ctx.rng
    kind = rng.random()
    if kind < REPRICE_SHARE or (kind >= START_SALE_SHARE and sale is None):
        return round_price(float(list_price) * rng.uniform(0.88, 1.15), currency), None
    if kind < START_SALE_SHARE:
        candidate = round_price(float(list_price) * rng.uniform(0.7, 0.93), currency)
        return list_price, candidate if Decimal("0") < candidate < list_price else None
    return list_price, None


@scenario("Catalogue maintenance: description/attributes edited, or a product discontinued (soft delete)")
def catalog_update(ctx: Context) -> None:
    rng = ctx.rng
    if not ctx.catalog:
        raise SkipScenarioError("empty catalogue")
    entry = ctx.catalog[rng.randrange(len(ctx.catalog))]
    if rng.chance(0.08) and len(ctx.catalog) > MIN_ACTIVE_PRODUCTS:
        ctx.pg_exec(
            "UPDATE sales.products SET is_active = false, deleted_at = now() WHERE product_id = %s",
            (entry.product_id,),
            "sales.products",
            "update",
        )
        ctx.catalog = [e for e in ctx.catalog if e.product_id != entry.product_id]
        ctx.catalog_cum = cumulative(zipf_weights(len(ctx.catalog)))
        return
    ctx.pg_exec(
        "UPDATE sales.products "
        "SET attributes = attributes || %s::jsonb, tags = array_append(tags, %s) "
        "WHERE product_id = %s",
        (json.dumps({"color": rng.pick(ref.COLORS)}), rng.pick(ref.PRODUCT_TAGS), entry.product_id),
        "sales.products",
        "update",
    )


@scenario("Customer signs up without ordering (crm.customers + crm.addresses inserts)")
def customer_signup(ctx: Context) -> None:
    _insert_customer(ctx)


@scenario(
    "Customer edits the profile: phone, opt-in, points, e-mail, preferences, addresses (insert/hard delete)"
)
def customer_update(ctx: Context) -> None:
    cid, locale = _customer(ctx)
    roll = ctx.rng.random()
    edit = next((edit for threshold, edit in PROFILE_EDITS if roll < threshold), _delete_spare_address)
    edit(ctx, cid, locale)


def _change_phone(ctx: Context, cid: int, locale: str) -> None:
    ctx.pg_exec(
        "UPDATE crm.customers SET phone = %s WHERE customer_id = %s",
        (ctx.people.fakers[locale].phone_number(), cid),
        "crm.customers",
        "update",
    )


def _toggle_opt_in(ctx: Context, cid: int, _locale: str) -> None:
    ctx.pg_exec(
        "UPDATE crm.customers SET marketing_opt_in = NOT marketing_opt_in WHERE customer_id = %s",
        (cid,),
        "crm.customers",
        "update",
    )


def _add_loyalty_points(ctx: Context, cid: int, _locale: str) -> None:
    ctx.pg_exec(
        "UPDATE crm.customers SET loyalty_points = loyalty_points + %s WHERE customer_id = %s",
        (ctx.rng.randrange(10, 500), cid),
        "crm.customers",
        "update",
    )


def _change_newsletter(ctx: Context, cid: int, _locale: str) -> None:
    ctx.pg_exec(
        "UPDATE crm.customers SET preferences = preferences || %s::jsonb WHERE customer_id = %s",
        (json.dumps({"newsletter": ctx.rng.pick(("weekly", "monthly", "never"))}), cid),
        "crm.customers",
        "update",
    )


def _add_address(ctx: Context, cid: int, _locale: str) -> None:
    row = ctx.pg_one(
        "SELECT customer_id, locale, country_code, first_name, last_name "
        "FROM crm.customers WHERE customer_id = %s",
        (cid,),
    )
    cust = dict(zip(("customer_id", "locale", "country_code", "first_name", "last_name"), row, strict=True))
    a = ctx.people.address(0, cust, ctx.rng.pick(("shipping", "billing")), False, None)  # type: ignore[arg-type]
    _insert_address(ctx, a)


def _delete_spare_address(ctx: Context, cid: int, _locale: str) -> None:
    victim = ctx.pg_one(
        "SELECT a.address_id FROM crm.addresses a "
        "WHERE a.customer_id = %s AND NOT a.is_default AND NOT EXISTS (SELECT 1 "
        "FROM sales.orders o "
        "WHERE o.shipping_address_id = a.address_id OR o.billing_address_id = a.address_id) "
        "ORDER BY a.address_id LIMIT 1",
        (cid,),
    )
    if victim is not None:
        ctx.pg_exec(
            "DELETE FROM crm.addresses WHERE address_id = %s", (victim[0],), "crm.addresses", "delete"
        )
        return
    ctx.pg_exec(
        "UPDATE crm.customers SET loyalty_points = loyalty_points + 1 WHERE customer_id = %s",
        (cid,),
        "crm.customers",
        "update",
    )


# cumulative probabilities of the profile edits; the rest deletes a spare address
PROFILE_EDITS: tuple[tuple[float, Callable[[Context, int, str], None]], ...] = (
    (0.3, _change_phone),
    (0.5, _toggle_opt_in),
    (0.7, _add_loyalty_points),
    (0.8, _change_newsletter),
    (0.9, _add_address),
)


@scenario("Account erasure (GDPR): a customer without orders is hard-deleted, addresses cascade")
def customer_delete(ctx: Context) -> None:
    cid = ctx.pools["deletable_customers"].take(ctx.rng)
    if ctx.pg_one("SELECT 1 FROM sales.orders WHERE customer_id = %s", (cid,)):
        raise SkipScenarioError("customer has orders")
    n = ctx.pg_one("SELECT count(*) FROM crm.addresses WHERE customer_id = %s", (cid,))[0]
    cur = ctx.pg_exec("DELETE FROM crm.customers WHERE customer_id = %s", (cid,), "crm.customers", "delete")
    if cur.rowcount:
        ctx.count_op("postgres", "crm.addresses", "delete", n)


@scenario(
    "Paid order fulfilled: shipments created per warehouse (MySQL), stock reserved, order -> processing"
)
def fulfil_order(ctx: Context) -> None:
    rng = ctx.rng
    oid = ctx.pools["paid_orders"].take(rng)
    o = ctx.pg_one(
        "SELECT o.status, o.order_number, o.currency, o.ship_to_city, o.ship_to_state, "
        "o.ship_to_postal_code, o.ship_to_country, c.first_name, c.last_name "
        "FROM sales.orders o "
        "JOIN crm.customers c USING (customer_id) "
        "WHERE o.order_id = %s FOR UPDATE OF o",
        (oid,),
    )
    if o is None or o[0] != "paid":
        raise SkipScenarioError("order not paid")
    if ctx.my_one("SELECT 1 FROM shipments WHERE order_id = %s LIMIT 1", (oid,)):
        raise SkipScenarioError("already has shipments")
    _status, number, currency, city, state, postal, country, first, last = o
    lines = _lines_from_db(ctx, oid)
    weights = {ln.sku: ln.weight_kg for _, ln in lines}
    items = [lg.AllocItem(iid, ln.sku, ln.quantity) for iid, ln in lines]
    candidates = ctx.wh_by_country.get(country) or sorted(ctx.warehouses)
    skus = sorted({it.sku for it in items})
    carried = {
        (r[0], r[1])
        for r in ctx.my_all(
            "SELECT warehouse_id, sku FROM inventory "
            f"WHERE sku IN ({', '.join(['%s'] * len(skus))}) ORDER BY 1, 2",
            skus,
        )
    }
    for wh, its in lg.allocate(items, candidates, lambda w, s: (w, s) in carried):
        weight = sum((weights[it.sku] * it.quantity for it in its), Decimal("0"))
        carrier, level = lg.pick_carrier(rng, country), lg.pick_service_level(rng)
        cur = ctx.my_exec(
            "INSERT INTO shipments (shipment_number, order_id, order_number, warehouse_id, carrier, "
            "service_level, status, recipient_name, destination_city, destination_state, "
            "destination_postal_code, destination_country, package_count, weight_kg, shipping_cost, "
            "currency, items, signature_required) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'created', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                lg.shipment_number(rng),
                oid,
                number,
                wh,
                carrier,
                level,
                f"{first.strip()} {last.strip()}",
                ctx.mess.city(city.strip()),
                state.upper(),
                postal,
                country,
                max(1, len(its)),
                max(weight, Decimal("0.010")),
                lg.shipping_cost(rng, weight, level, currency),
                currency,
                json.dumps(lg.shipment_items_json(its)),
                rng.chance(0.1),
            ),
            "shipments",
            "insert",
        )
        sid = cur.lastrowid
        w = ctx.warehouses[wh]
        _event(ctx, sid, "created", EventPlace(w["city"], w["state_code"], w["country_code"]), carrier)
        for it in its:
            ctx.my_exec(
                "INSERT INTO inventory (warehouse_id, sku, quantity_on_hand, quantity_reserved) "
                "VALUES (%s, %s, 0, %s) "
                "ON DUPLICATE KEY UPDATE quantity_reserved = quantity_reserved + %s",
                (wh, it.sku, it.quantity, it.quantity),
            )
            ctx.count_op("mysql", "inventory", "update", 1)
        ctx.pools["active_shipments"].add(sid)
    ctx.pg_exec(
        "UPDATE sales.orders SET status = 'processing' WHERE order_id = %s AND status = 'paid'",
        (oid,),
        "sales.orders",
        "update",
    )


NEXT_STATUS = {"created": "picking", "picking": "packed", "packed": "shipped", "shipped": "in_transit"}


@scenario(
    "Shipment advances one step (pick, pack, ship, transit, deliver) with a carrier event; stock leaves on "
    "ship"
)
def shipment_progress(ctx: Context) -> None:
    rng = ctx.rng
    sid = ctx.pools["active_shipments"].take(rng)
    s = ctx.my_one(
        "SELECT order_id, order_number, warehouse_id, carrier, service_level, status, items, "
        "destination_city, destination_state, destination_country "
        "FROM shipments WHERE shipment_id = %s FOR UPDATE",
        (sid,),
    )
    if s is None or s[5] in ("delivered", "cancelled"):
        raise SkipScenarioError("shipment closed")
    oid, number, wh, carrier, level, status, items, city, state, country = s
    shipment = ActiveShipment(sid, oid, number, wh, carrier, level, status, items, city, state, country)
    destination = EventPlace(shipment.city, shipment.state, shipment.country)
    if shipment.status == "in_transit" and rng.chance(0.05):
        _event(ctx, sid, "exception", destination, shipment.carrier)
        ctx.pools["active_shipments"].add(sid)
        return
    new = _next_shipment_status(ctx, shipment.status)
    o = ctx.pg_one("SELECT status FROM sales.orders WHERE order_id = %s FOR UPDATE", (shipment.order_id,))
    if o is None or o[0] == "cancelled":
        raise SkipScenarioError("order cancelled")
    _set_shipment_status(ctx, shipment, new)
    _event(ctx, sid, new, _event_place(ctx, shipment, new, destination), shipment.carrier)
    if new == "shipped":
        ctx.pg_exec(
            "UPDATE sales.orders "
            "SET status = 'shipped', shipped_at = now() "
            "WHERE order_id = %s AND status = 'processing'",
            (shipment.order_id,),
            "sales.orders",
            "update",
        )
    if new == "delivered":
        _deliver_order_if_complete(ctx, shipment)
    else:
        ctx.pools["active_shipments"].add(sid)


@dataclass(frozen=True)
class ActiveShipment:
    shipment_id: int
    order_id: int
    order_number: str
    warehouse_id: int
    carrier: str
    level: str
    status: str
    items: str
    city: str
    state: str
    country: str


def _next_shipment_status(ctx: Context, status: str) -> str:
    if status == "in_transit":
        return "in_transit" if ctx.rng.chance(0.35) else "out_for_delivery"
    if status == "out_for_delivery":
        return "delivered"
    return NEXT_STATUS[status]


def _set_shipment_status(ctx: Context, shipment: ActiveShipment, new: str) -> None:
    rng = ctx.rng
    sid = shipment.shipment_id
    if new == "shipped":
        _release_or_ship(ctx, shipment.warehouse_id, json.loads(shipment.items), True, shipment.order_number)
        ctx.my_exec(
            "UPDATE shipments "
            f"SET status = 'shipped', shipped_at = {NOW_MY}, tracking_code = %s, "
            "estimated_delivery_on = DATE(UTC_TIMESTAMP() + INTERVAL %s DAY) "
            "WHERE shipment_id = %s",
            (lg.tracking_code(rng, shipment.carrier), round(lg.transit_days(rng, shipment.level)), sid),
            "shipments",
            "update",
        )
    elif new == "delivered":
        ctx.my_exec(
            f"UPDATE shipments SET status = 'delivered', delivered_at = {NOW_MY} WHERE shipment_id = %s",
            (sid,),
            "shipments",
            "update",
        )
    else:
        ctx.my_exec(
            "UPDATE shipments SET status = %s WHERE shipment_id = %s", (new, sid), "shipments", "update"
        )


def _event_place(ctx: Context, shipment: ActiveShipment, new: str, destination: EventPlace) -> EventPlace:
    warehouse = ctx.warehouses.get(shipment.warehouse_id)
    if new not in ("picking", "packed", "shipped") or not warehouse:
        return destination
    return EventPlace(warehouse["city"], warehouse["state_code"], shipment.country)


def _deliver_order_if_complete(ctx: Context, shipment: ActiveShipment) -> None:
    oid = shipment.order_id
    still_open = ctx.my_one(
        "SELECT count(*) FROM shipments "
        "WHERE order_id = %s AND shipment_id <> %s AND status NOT IN ('delivered', 'cancelled')",
        (oid, shipment.shipment_id),
    )[0]
    if still_open:
        return
    ctx.pg_exec(
        "UPDATE sales.orders "
        "SET status = 'delivered', delivered_at = now() "
        "WHERE order_id = %s AND status IN ('processing', 'shipped')",
        (oid,),
        "sales.orders",
        "update",
    )
    ctx.pools["delivered_orders"].add(oid)


@scenario("Cycle count: a stock adjustment movement and the matching inventory update")
def stock_adjustment(ctx: Context) -> None:
    rng = ctx.rng
    row = ctx.my_one(
        "SELECT inventory_id, warehouse_id, sku, quantity_on_hand "
        "FROM inventory WHERE inventory_id >= %s "
        "ORDER BY inventory_id LIMIT 1 FOR UPDATE",
        (ctx.random_id("inventory"),),
    )
    if row is None:
        raise SkipScenarioError("no inventory")
    inv_id, wh, sku, on_hand = row
    delta = rng.pick([-3, -2, -1, 1, 2, 3])
    if on_hand + delta < 0:
        delta = abs(delta)
    _movement(ctx, StockChange(wh, sku, delta, "adjustment", "cycle_count", note="Cycle count"))
    ctx.my_exec(
        f"UPDATE inventory SET last_counted_at = {NOW_MY} WHERE inventory_id = %s",
        (inv_id,),
        "inventory",
        "update",
    )


@scenario("Buyer drafts a purchase order for low-stock SKUs of one warehouse")
def purchase_order(ctx: Context) -> None:
    rng = ctx.rng
    if not ctx.warehouses:
        raise SkipScenarioError("no warehouses")
    wh = rng.pick(sorted(ctx.warehouses))
    low = ctx.my_all(
        "SELECT sku, reorder_quantity FROM inventory "
        "WHERE warehouse_id = %s "
        "ORDER BY (quantity_on_hand - quantity_reserved - reorder_point), sku "
        "LIMIT 20",
        (wh,),
    )
    if not low:
        raise SkipScenarioError("nothing stocked")
    reorder = dict(low)
    offers = ctx.my_all(
        "SELECT sp.supplier_id, sp.sku, sp.unit_cost, sp.currency, sp.min_order_qty "
        "FROM supplier_products sp "
        "JOIN suppliers s USING (supplier_id) "
        f"WHERE s.is_deleted = 0 AND sp.sku IN ({', '.join(['%s'] * len(reorder))}) "
        "ORDER BY sp.is_preferred DESC, sp.supplier_id, sp.sku",
        list(reorder),
    )
    if not offers:
        raise SkipScenarioError("no supplier")
    by_sup: dict[int, list[tuple[object, ...]]] = {}
    for o in offers:
        by_sup.setdefault(o[0], []).append(o)
    sup = max(by_sup, key=lambda k: (len(by_sup[k]), -k))
    chosen = by_sup[sup][: rng.randrange(1, 7)]
    lines = [
        (sku, _order_quantity(int(moq), int(reorder[sku])), cost)  # type: ignore[call-overload]
        for _, sku, cost, _, moq in chosen
    ]
    total = sum((Decimal(q) * c for _, q, c in lines), Decimal("0"))  # type: ignore[misc,operator]
    cur = ctx.my_exec(
        "INSERT INTO purchase_orders (po_number, supplier_id, warehouse_id, status, currency, "
        "total_amount) "
        "VALUES (%s, %s, %s, 'draft', %s, %s)",
        (f"PO-{rng.code(10)}", sup, wh, chosen[0][3], commerce.money(total)),
        "purchase_orders",
        "insert",
    )
    po_id = cur.lastrowid
    for n, (sku, qty, cost) in enumerate(lines, start=1):
        ctx.my_exec(
            "INSERT INTO purchase_order_lines (po_id, line_number, sku, quantity_ordered, unit_cost) "
            "VALUES (%s, %s, %s, %s, %s)",
            (po_id, n, sku, qty, cost),
            "purchase_order_lines",
            "insert",
        )
    ctx.pools["open_purchase_orders"].add(po_id)


def _order_quantity(min_order_qty: int, wanted: int) -> int:
    return max(min_order_qty, (wanted // min_order_qty) * min_order_qty)


@scenario(
    "Purchase order advances: draft -> submitted (or discarded: hard DELETE) -> confirmed -> received "
    "(stock in)"
)
def purchase_order_progress(ctx: Context) -> None:
    po_id = ctx.pools["open_purchase_orders"].take(ctx.rng)
    po = ctx.my_one(
        "SELECT status, po_number, warehouse_id FROM purchase_orders WHERE po_id = %s FOR UPDATE", (po_id,)
    )
    if po is None or po[0] not in ("draft", "submitted", "confirmed"):
        raise SkipScenarioError("po closed")
    status, number, wh = po
    advance = {"draft": _submit_or_discard_po, "submitted": _confirm_or_cancel_po}.get(status, _receive_po)
    if advance(ctx, po_id, number, wh):
        ctx.pools["open_purchase_orders"].add(po_id)


def _submit_or_discard_po(ctx: Context, po_id: int, _number: str, _wh: int) -> bool:
    """Each ``*_po`` step returns True while the purchase order stays open."""
    if ctx.rng.chance(0.25):
        n = ctx.my_one("SELECT count(*) FROM purchase_order_lines WHERE po_id = %s", (po_id,))[0]
        ctx.my_exec("DELETE FROM purchase_orders WHERE po_id = %s", (po_id,), "purchase_orders", "delete")
        ctx.count_op("mysql", "purchase_order_lines", "delete", n)
        return False
    ctx.my_exec(
        f"UPDATE purchase_orders SET status = 'submitted', ordered_at = {NOW_MY} WHERE po_id = %s",
        (po_id,),
        "purchase_orders",
        "update",
    )
    return True


def _confirm_or_cancel_po(ctx: Context, po_id: int, _number: str, _wh: int) -> bool:
    rng = ctx.rng
    new = "cancelled" if rng.chance(0.05) else "confirmed"
    ctx.my_exec(
        "UPDATE purchase_orders "
        "SET status = %s, expected_on = DATE(UTC_TIMESTAMP() + INTERVAL %s DAY) "
        "WHERE po_id = %s",
        (new, rng.randrange(3, 30), po_id),
        "purchase_orders",
        "update",
    )
    return new != "cancelled"


def _receive_po(ctx: Context, po_id: int, number: str, wh: int) -> bool:
    rng = ctx.rng
    for line_id, sku, qty in ctx.my_all(
        "SELECT po_line_id, sku, quantity_ordered "
        "FROM purchase_order_lines WHERE po_id = %s "
        "ORDER BY line_number",
        (po_id,),
    ):
        got = qty if rng.chance(0.85) else max(1, int(qty * rng.uniform(0.8, 0.99)))
        ctx.my_exec(
            "UPDATE purchase_order_lines SET quantity_received = %s WHERE po_line_id = %s",
            (got, line_id),
            "purchase_order_lines",
            "update",
        )
        _movement(ctx, StockChange(wh, sku, got, "receipt", "purchase_order", number))
    ctx.my_exec(
        f"UPDATE purchase_orders SET status = 'received', received_at = {NOW_MY} WHERE po_id = %s",
        (po_id,),
        "purchase_orders",
        "update",
    )
    return False
