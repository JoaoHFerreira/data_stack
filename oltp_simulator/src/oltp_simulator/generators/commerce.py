"""Order pricing and payment details, shared by the seed and the workload.

All money is ``Decimal`` with 2 places; totals satisfy the database CHECKs exactly:
``line_total = quantity * unit_price - discount_amount`` and
``grand_total = subtotal - discount_total + shipping_total + tax_total``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.rng import Rand, money

ZERO = Decimal("0.00")
ITEM_COUNTS = ([1, 2, 3, 4, 5], [45, 28, 15, 8, 4])
QUANTITIES = ([1, 2, 3, 4], [70, 20, 7, 3])


@dataclass(frozen=True)
class PricedProduct:
    product_id: int
    sku: str
    name: str
    unit_price: Decimal
    weight_kg: Decimal


@dataclass
class Line:
    line_number: int
    product_id: int
    sku: str
    product_name: str
    quantity: int
    unit_price: Decimal
    discount_amount: Decimal
    weight_kg: Decimal

    @property
    def line_total(self) -> Decimal:
        return self.quantity * self.unit_price - self.discount_amount


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    discount_total: Decimal
    shipping_total: Decimal
    tax_total: Decimal

    @property
    def grand_total(self) -> Decimal:
        return self.subtotal - self.discount_total + self.shipping_total + self.tax_total


MULTI_BUY_MIN_QUANTITY = 3
NOVEMBER = 11
INSTALLMENTS_MIN_AMOUNT_BRL = 150


def order_number(order_id: int, placed_at: datetime) -> str:
    """The cross-database order key: ``ORD-2026-00001234``."""
    return f"ORD-{placed_at.year}-{order_id:08d}"


def build_lines(rng: Rand, products: list[PricedProduct]) -> list[Line]:
    lines = []
    for n, p in enumerate(products, start=1):
        qty = rng.pick(*QUANTITIES)
        discount = ZERO
        if qty >= MULTI_BUY_MIN_QUANTITY and rng.chance(0.5):  # multi-buy promotion: 5% off the line
            discount = money(p.unit_price * qty * Decimal("0.05"))
        lines.append(Line(n, p.product_id, p.sku, p.name.strip(), qty, p.unit_price, discount, p.weight_kg))
    return lines


def pick_coupon(rng: Rand, mess: Messifier, country: str, placed_at: datetime) -> tuple[str, str] | None:
    """(stored code, canonical code) or None. Stored codes have case/whitespace mess."""
    if not rng.chance(0.08):
        return None
    codes = [
        c
        for c, (_, _, only) in ref.COUPONS.items()
        if (only is None or only == country) and (c != "BLACKFRIDAY20" or placed_at.month == NOVEMBER)
    ]
    code = rng.pick(codes)
    stored = mess.text(code, 3) or code
    return stored, code


def compute_totals(lines: list[Line], country: str, coupon: str | None) -> Totals:
    subtotal = sum((ln.line_total for ln in lines), ZERO)
    discount = ZERO
    free_shipping = False
    if coupon:
        kind, value, _ = ref.COUPONS[coupon]
        if kind == "pct":
            discount = money(subtotal * value)
        else:
            free_shipping = True
    threshold, tiers = ref.SHIPPING_RULES[country]
    weight = float(sum((ln.weight_kg * ln.quantity for ln in lines), Decimal("0")))
    shipping = ZERO
    if not free_shipping and subtotal - discount < threshold:
        shipping = next(price for limit, price in tiers if weight <= limit)
    tax = money((subtotal - discount) * ref.TAX_RATES[country])
    return Totals(subtotal, discount, shipping, tax)


@dataclass(frozen=True)
class PaymentDetails:
    method: str
    provider: str
    installments: int
    card_brand: str | None
    card_last4: str | None


def payment_details(rng: Rand, country: str, amount: Decimal, method: str | None = None) -> PaymentDetails:
    methods = ref.PAYMENT_METHODS[country]
    method = method or rng.pick([m for m, _ in methods], [w for _, w in methods])
    provider = rng.pick(ref.PAYMENT_PROVIDERS[(country, method)])
    installments = 1
    card_brand = card_last4 = None
    if method in ("credit_card", "debit_card"):
        brands = ref.CARD_BRANDS[country]
        card_brand = rng.pick([b for b, _ in brands], [w for _, w in brands])
        card_last4 = rng.digits(4)
        if method == "credit_card" and country == "BR" and amount > INSTALLMENTS_MIN_AMOUNT_BRL:
            installments = rng.pick([1, 2, 3, 4, 5, 6, 10, 12], [30, 15, 15, 8, 8, 10, 9, 5])
    return PaymentDetails(method, provider, installments, card_brand, card_last4)


def provider_reference(rng: Rand, provider: str) -> str:
    prefixes = {"stripe": "pi_", "adyen": "ADY", "pagseguro": "PAGS", "mercadopago": "MP", "paypal": "PAYID-"}
    return prefixes.get(provider, "GC") + rng.code(16)


def payment_row(  # noqa: PLR0913, PLR0917 -- every argument is a column of the row
    payment_id: int,
    uuid_: Any,
    order_id: int,
    attempt: int,
    details: PaymentDetails,
    amount: Decimal,
    currency: str,
    created_at: datetime,
) -> dict[str, Any]:
    """A new payment attempt in ``pending`` state; lifecycle columns start NULL."""
    return {
        "payment_id": payment_id,
        "payment_uuid": uuid_,
        "order_id": order_id,
        "attempt": attempt,
        "method": details.method,
        "status": "pending",
        "amount": amount,
        "currency": currency,
        "installments": details.installments,
        "provider": details.provider,
        "provider_reference": None,
        "card_brand": details.card_brand,
        "card_last4": details.card_last4,
        "authorized_at": None,
        "captured_at": None,
        "failed_at": None,
        "failure_reason": None,
        "refunded_amount": ZERO,
        "created_at": created_at,
        "updated_at": created_at,
    }


def order_metadata(rng: Rand, channel: str) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "device": "mobile" if channel == "mobile_app" else rng.pick(("desktop", "mobile", "tablet"))
    }
    if channel in ("web", "mobile_app") and rng.chance(0.6):
        meta["utm_source"] = rng.pick(("google", "instagram", "newsletter", "tiktok", "affiliate"))
        meta["utm_medium"] = rng.pick(("cpc", "social", "email", "referral"))
    if channel == "marketplace":
        meta["marketplace"] = rng.pick(("mercadolivre", "amazon", "magalu", "walmart"))
    if channel == "mobile_app":
        meta["app_version"] = f"{rng.randrange(3, 6)}.{rng.randrange(0, 20)}.{rng.randrange(0, 10)}"
    return meta
