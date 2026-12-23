"""Compare every measure of the gold tables with the source rows.

The expected values are added up here in Python, row by row, from docs/business-rules.md. The SQL of
the pipeline is not reused: a mistake in it would otherwise confirm itself.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol

Row = Mapping[str, Any]
Key = tuple[Any, ...]
Rows = Mapping[str, list[Row]]

SALE_STATUSES = frozenset({"paid", "processing", "shipped", "delivered", "refunded"})
SECONDS_PER_DAY = 86400
# Money is stored in cents, and an average is rounded to them.
HALF_A_CENT = Decimal("0.005")


@dataclass(frozen=True)
class GoldTable:
    """A gold table: the columns of its key, and its measures computed from the source rows."""

    name: str
    keys: tuple[str, ...]
    sources: tuple[str, ...]
    expected: Callable[[Rows], dict[Key, dict[str, Any]]]


class RowSource(Protocol):
    def rows(self, dataset: str) -> list[Row]: ...


class GoldLake(Protocol):
    def gold(self, name: str) -> list[Row]: ...


def utc(moment: datetime) -> datetime:
    """PostgreSQL gives times with an offset; the MySQL ones have none and are UTC."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def daily_sales(rows: Rows) -> dict[Key, dict[str, Any]]:
    days: dict[Key, dict[str, Any]] = defaultdict(
        lambda: {"orders": 0, "cancelled_orders": 0, "gross": Decimal(0), "discount": Decimal(0), "refund": 0}
    )
    item_discounts: dict[int, Decimal] = defaultdict(Decimal)
    for item in rows["order_items"]:
        item_discounts[item["order_id"]] += item["discount_amount"]
    orders = {order["order_id"]: order for order in rows["orders"]}
    for order in orders.values():
        labels = _labels(utc(order["placed_at"]).date(), order)
        if order["status"] == "cancelled":
            days[labels]["cancelled_orders"] += 1
        elif order["status"] in SALE_STATUSES:
            discount = order["discount_total"] + item_discounts[order["order_id"]]
            days[labels]["orders"] += 1
            days[labels]["discount"] += discount
            days[labels]["gross"] += order["grand_total"] + discount
    for refund in rows["refunds"]:
        refunded = orders.get(refund["order_id"])
        if refunded and refund["status"] == "processed" and refunded["status"] in SALE_STATUSES:
            days[_labels(utc(refund["processed_at"]).date(), refunded)]["refund"] += refund["amount"]
    return {key: _daily_measures(day) for key, day in days.items()}


def _labels(day: date, order: Row) -> Key:
    return (day, order["currency"], order["channel"], order["ship_to_country"].upper())


def _daily_measures(day: Row) -> dict[str, Any]:
    billed = day["gross"] - day["discount"]
    return {
        "orders": day["orders"],
        "cancelled_orders": day["cancelled_orders"],
        "gross_amount": day["gross"],
        "discount_amount": day["discount"],
        "refund_amount": day["refund"],
        "net_amount": billed - day["refund"],
        "average_order_value": billed / day["orders"] if day["orders"] else None,
    }


def product_sales(rows: Rows) -> dict[Key, dict[str, Any]]:
    orders = {order["order_id"]: order for order in rows["orders"] if order["status"] in SALE_STATUSES}
    products = {product["product_id"]: product for product in rows["products"]}
    categories = {category["category_id"]: category for category in rows["categories"]}
    totals: dict[Key, dict[str, Any]] = {}
    for item in rows["order_items"]:
        order = orders.get(item["order_id"])
        if order is None:
            continue
        product = products[item["product_id"]]
        category = categories[product["category_id"]]
        parent = categories.get(category["parent_category_id"], {"name": None})
        measures = totals.setdefault(
            (utc(order["placed_at"]).date(), order["currency"], item["product_id"]),
            {
                "sku": product["sku"],
                "category": category["name"],
                "parent_category": parent["name"],
                "units": 0,
                "item_gross_amount": Decimal(0),
                "item_discount_amount": Decimal(0),
                "item_net_amount": Decimal(0),
            },
        )
        measures["units"] += item["quantity"]
        measures["item_gross_amount"] += item["quantity"] * item["unit_price"]
        measures["item_discount_amount"] += item["discount_amount"]
        measures["item_net_amount"] += item["line_total"]
    return totals


def delivery_performance(rows: Rows) -> dict[Key, dict[str, Any]]:
    codes = {warehouse["warehouse_id"]: warehouse["warehouse_code"] for warehouse in rows["warehouses"]}
    groups: dict[Key, list[Row]] = defaultdict(list)
    for shipment in rows["shipments"]:
        if shipment["shipped_at"] is not None:
            month = utc(shipment["shipped_at"]).date().replace(day=1)
            groups[month, shipment["warehouse_id"], shipment["carrier"]].append(shipment)
    return {
        key: {"warehouse_code": codes[key[1]], **_delivery_measures(shipments)}
        for key, shipments in groups.items()
    }


def _delivery_measures(shipments: list[Row]) -> dict[str, Any]:
    delivered = [s for s in shipments if s["delivered_at"] is not None]
    estimated = [s for s in delivered if s["estimated_delivery_on"] is not None]
    on_time = [s for s in estimated if utc(s["delivered_at"]).date() <= s["estimated_delivery_on"]]
    days = sorted((s["delivered_at"] - s["shipped_at"]).total_seconds() / SECONDS_PER_DAY for s in delivered)
    return {
        "shipments": len(shipments),
        "delivered": len(delivered),
        "on_time": len(on_time),
        "late": len(estimated) - len(on_time),
        "days_to_deliver_avg": sum(days) / len(days) if days else None,
        "days_to_deliver_p95": percentile(days, 0.95) if days else None,
    }


def percentile(ordered: list[float], fraction: float) -> float:
    """Between the two values around the position, in proportion to the distance."""
    position = (len(ordered) - 1) * fraction
    below, above = math.floor(position), math.ceil(position)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


GOLD_TABLES = (
    GoldTable(
        "daily_sales",
        ("day", "currency", "channel", "country"),
        ("orders", "order_items", "refunds"),
        daily_sales,
    ),
    GoldTable(
        "product_sales",
        ("day", "currency", "product_id"),
        ("orders", "order_items", "products", "categories"),
        product_sales,
    ),
    GoldTable(
        "delivery_performance",
        ("month", "warehouse_id", "carrier"),
        ("shipments", "warehouses"),
        delivery_performance,
    ),
)


def compare_gold(
    source: RowSource, lake: GoldLake, tables: Iterable[GoldTable] = GOLD_TABLES
) -> Iterator[tuple[str, int, str | None]]:
    """(table, rows, problem) of each gold table; the problem is None when every value agrees."""
    for table in tables:
        try:
            actual = lake.gold(table.name)
        except FileNotFoundError as error:
            yield table.name, 0, f"no dataset in the lake: {error}"
            continue
        expected = table.expected({name: source.rows(name) for name in table.sources})
        yield table.name, len(actual), _first_problems(table, expected, actual)


def _first_problems(table: GoldTable, expected: dict[Key, dict[str, Any]], actual: list[Row]) -> str | None:
    if not expected:
        return "the source has no rows for it, so nothing was tested"
    found = {tuple(row[key] for key in table.keys): row for row in actual}
    problems = [f"{_text(key)} is missing" for key in expected.keys() - found.keys()]
    problems += [f"{_text(key)} is unexpected" for key in found.keys() - expected.keys()]
    if len(actual) != len(found):
        problems.append(f"{len(actual) - len(found)} repeated keys")
    for key in expected.keys() & found.keys():
        problems += _wrong_measures(key, expected[key], found[key])
    return f"{len(problems)} differences: {'; '.join(problems[:5])}" if problems else None


def _wrong_measures(key: Key, expected: Row, found: Row) -> list[str]:
    return [
        f"{_text(key)} {measure}: expected {wanted}, found {found.get(measure)}"
        for measure, wanted in expected.items()
        if not _agree(wanted, found.get(measure))
    ]


def _agree(wanted: Any, found: Any) -> bool:
    if isinstance(wanted, Decimal) and isinstance(found, Decimal):
        return abs(wanted - found) <= HALF_A_CENT
    if isinstance(wanted, float) and isinstance(found, float):
        return math.isclose(wanted, found, rel_tol=1e-9, abs_tol=1e-9)
    return bool(wanted == found)


def _text(key: Iterable[Any]) -> str:
    return "/".join(str(part) for part in key)
