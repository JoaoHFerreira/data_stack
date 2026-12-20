"""Shipments and carrier events (MySQL ``operations``), shared by seed and workload."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.messy import Messifier, strip_accents
from oltp_simulator.rng import Rand, money

SERVICE_LEVELS = (("standard", 70), ("express", 25), ("same_day", 5))
#: (min, max) transit days by service level
TRANSIT_DAYS = {"standard": (2.0, 8.0), "express": (1.0, 3.0), "same_day": (0.2, 0.6)}
#: statuses in lifecycle order; "in_transit" may repeat
LIFECYCLE = ("created", "picking", "packed", "shipped", "in_transit", "out_for_delivery", "delivered")
ACTIVE_PRE_SHIP = ("created", "picking", "packed")
SHIPPED_OR_LATER = ("shipped", "in_transit", "out_for_delivery", "delivered")

EVENT_DESCRIPTIONS = {
    "created": "Shipment created",
    "picking": "Picking started",
    "packed": "Packed and labelled",
    "shipped": "Handed over to carrier",
    "in_transit": "In transit",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "cancelled": "Shipment cancelled",
}


@dataclass(frozen=True)
class AllocItem:
    order_item_id: int
    sku: str
    quantity: int


def allocate(
    items: Sequence[AllocItem],
    candidates: Sequence[int],
    carries: Callable[[int, str], bool],
) -> list[tuple[int, list[AllocItem]]]:
    """Split an order across warehouses, greedily.

    Repeatedly pick the candidate warehouse (in preference order) that carries the
    most remaining SKUs. Items no candidate carries go to the first candidate
    (the caller then creates the inventory row). Deterministic for equal inputs.
    """
    remaining = list(items)
    out: list[tuple[int, list[AllocItem]]] = []
    while remaining:
        best: int | None = None
        best_items: list[AllocItem] = []
        for wh in candidates:
            got = [it for it in remaining if carries(wh, it.sku)]
            if len(got) > len(best_items):
                best, best_items = wh, got
        if best is None:
            best, best_items = candidates[0], list(remaining)
        out.append((best, best_items))
        taken = {id(it) for it in best_items}
        remaining = [it for it in remaining if id(it) not in taken]
    return out


def pick_carrier(rng: Rand, country: str) -> str:
    carriers = ref.CARRIERS_BY_COUNTRY[country]
    return rng.pick([c for c, _ in carriers], [w for _, w in carriers])


def pick_service_level(rng: Rand) -> str:
    return rng.pick([s for s, _ in SERVICE_LEVELS], [w for _, w in SERVICE_LEVELS])


def transit_days(rng: Rand, level: str) -> float:
    lo, hi = TRANSIT_DAYS[level]
    return rng.uniform(lo, hi)


def tracking_code(rng: Rand, carrier: str) -> str:
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    if carrier == "correios":
        return f"{rng.pick(letters)}{rng.pick(letters)}{rng.digits(9)}BR"
    if carrier == "jadlog":
        return rng.digits(14)
    if carrier == "loggi":
        return f"LGI{rng.code(10)}"
    if carrier == "ups":
        return f"1Z{rng.code(16)}"
    if carrier == "fedex":
        return rng.digits(12)
    return f"9400{rng.digits(18)}"  # usps


def shipment_number(rng: Rand) -> str:
    return f"SHP-{rng.code(10)}"


def shipping_cost(rng: Rand, weight_kg: Decimal, level: str, currency: str) -> Decimal:
    """What the carrier charges us (differs from what the customer paid)."""
    base = 4.0 + float(weight_kg) * 1.1
    mult = {"standard": 1.0, "express": 1.8, "same_day": 2.6}[level]
    fx = ref.FX_BRL_PER_USD if currency == "BRL" else 1.0
    return money(base * mult * fx * rng.uniform(0.9, 1.15))


def event_location(rng: Rand, mess: Messifier, city: str, state: str, country: str) -> str:
    """Free-text location as carriers send it -- deliberately inconsistent."""
    plain = strip_accents(city)
    styles = (
        f"{city} - {state}",
        f"{city}/{state}",
        f"{plain.upper()} - {state}",
        f"{city}, {state}, {country}",
        f"{plain}, {state}",
    )
    idx = 0 if not mess.hit(6) else rng.randrange(1, len(styles))
    return styles[idx]


def carrier_payload(rng: Rand, carrier: str, event_type: str) -> dict[str, Any]:
    return {
        "carrier": carrier,
        "status_code": f"{event_type[:3].upper()}{rng.randrange(10, 99)}",
        "facility_id": f"F{rng.randrange(100, 999)}",
        "source": rng.pick(("webhook", "polling")),
    }


def shipment_items_json(items: Sequence[AllocItem]) -> list[dict[str, Any]]:
    return [{"order_item_id": it.order_item_id, "sku": it.sku, "quantity": it.quantity} for it in items]
