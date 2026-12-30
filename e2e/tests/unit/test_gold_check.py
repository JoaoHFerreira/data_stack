"""The expected gold values, worked out by hand for a few rows, and the comparison with the lake."""

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from pipeline_e2e.gold_check import (
    GOLD_TABLES,
    compare_gold,
    daily_sales,
    delivery_performance,
    product_sales,
)
from pipeline_e2e.trino_check import expected_totals

SAO_PAULO = timezone(timedelta(hours=-3))


def order(order_id, placed_at, grand_total, **values):
    return {
        "order_id": order_id,
        "placed_at": placed_at,
        "grand_total": Decimal(grand_total),
        "status": "delivered",
        "discount_total": Decimal(0),
        "currency": "BRL",
        "channel": "web",
        "ship_to_country": "br",
        **values,
    }


def item(order_id, product_id, quantity, price, discount="0"):
    return {
        "order_id": order_id,
        "product_id": product_id,
        "quantity": quantity,
        "unit_price": Decimal(price),
        "discount_amount": Decimal(discount),
        "line_total": quantity * Decimal(price) - Decimal(discount),
    }


def refund(order_id, amount, processed_at, status="processed"):
    return {"order_id": order_id, "amount": Decimal(amount), "processed_at": processed_at, "status": status}


def shipment(shipped_at, delivered_at, estimated):
    moments = {"shipped_at": shipped_at, "delivered_at": delivered_at, "estimated_delivery_on": estimated}
    return {"warehouse_id": 1, "carrier": "ups", **moments}


ROWS = {
    "orders": [
        # 22:30 on 31 May in São Paulo is 1 June in UTC.
        order(1, datetime(2026, 5, 31, 22, 30, tzinfo=SAO_PAULO), "160", discount_total=Decimal(15)),
        order(2, datetime(2026, 6, 1, 9, tzinfo=UTC), "50", status="cancelled"),
        order(3, datetime(2026, 6, 1, 9, tzinfo=UTC), "70", status="pending"),
        order(4, datetime(2026, 6, 1, 9, tzinfo=UTC), "30", currency="USD"),
    ],
    "order_items": [item(1, 7, 2, "50", "5"), item(1, 8, 4, "15"), item(2, 7, 1, "50"), item(4, 7, 1, "30")],
    "refunds": [
        refund(1, "30", datetime(2026, 7, 2, 9, tzinfo=UTC)),
        refund(1, "10", datetime(2026, 7, 2, 10, tzinfo=UTC)),
        refund(1, "99", None, status="requested"),
        refund(2, "50", datetime(2026, 6, 1, 10, tzinfo=UTC)),
    ],
    "products": [
        {"product_id": 7, "sku": "A", "category_id": 2},
        {"product_id": 8, "sku": "B", "category_id": 1},
    ],
    "categories": [
        {"category_id": 1, "parent_category_id": None, "name": "Toys"},
        {"category_id": 2, "parent_category_id": 1, "name": "Puzzles"},
    ],
    "warehouses": [{"warehouse_id": 1, "warehouse_code": "SP1"}],
    # MySQL gives times without a time zone; they are UTC.
    "shipments": [
        shipment(datetime(2026, 5, 1), datetime(2026, 5, 3), date(2026, 5, 3)),
        shipment(datetime(2026, 5, 1), datetime(2026, 5, 5), date(2026, 5, 4)),
        shipment(datetime(2026, 5, 31, 23, 59), None, date(2026, 6, 4)),
        shipment(None, None, None),
    ],
}


class FakeSource:
    def __init__(self, rows=None):
        self.tables = ROWS if rows is None else rows

    def rows(self, dataset):
        return self.tables[dataset]


class FakeLake:
    """Gold tables without a mistake, unless `change` makes one."""

    def __init__(self, change=lambda table, rows: rows):
        self.change = change

    def gold(self, name):
        table = next(table for table in GOLD_TABLES if table.name == name)
        rows = [
            {**dict(zip(table.keys, key, strict=True)), **measures}
            for key, measures in table.expected(ROWS).items()
        ]
        return self.change(name, rows)


def problems(source, lake):
    return {name: problem for name, _, problem in compare_gold(source, lake) if problem}


def test_daily_sales_follow_the_business_rules():
    june, july = date(2026, 6, 1), date(2026, 7, 2)
    result = daily_sales(ROWS)
    assert set(result) == {(june, "BRL", "web", "BR"), (june, "USD", "web", "BR"), (july, "BRL", "web", "BR")}
    assert result[june, "BRL", "web", "BR"] == {
        "orders": 1,
        "cancelled_orders": 1,
        "gross_amount": 180,
        "discount_amount": 20,
        "refund_amount": 0,
        "net_amount": 160,
        "average_order_value": 160,
    }
    assert result[july, "BRL", "web", "BR"]["net_amount"] == -40
    assert result[july, "BRL", "web", "BR"]["average_order_value"] is None


def test_the_totals_of_each_currency():
    assert expected_totals(FakeSource()) == {"BRL": (1, Decimal(120)), "USD": (1, Decimal(30))}


def test_product_sales_leave_out_cancelled_and_pending_orders():
    result = product_sales(ROWS)
    assert {key[1:]: measures["units"] for key, measures in result.items()} == {
        ("BRL", 7): 2,
        ("BRL", 8): 4,
        ("USD", 7): 1,
    }
    cube = result[date(2026, 6, 1), "BRL", 7]
    assert (cube["item_gross_amount"], cube["item_net_amount"]) == (100, 95)
    assert (cube["category"], cube["parent_category"]) == ("Puzzles", "Toys")


def test_delivery_performance():
    (measures,) = delivery_performance(ROWS).values()
    assert (measures["shipments"], measures["delivered"]) == (3, 2)
    assert (measures["on_time"], measures["late"]) == (1, 1)
    assert measures["days_to_deliver_avg"] == 3
    assert measures["days_to_deliver_p95"] == pytest.approx(3.9)


def test_equal_tables_have_no_problem():
    assert problems(FakeSource(), FakeLake()) == {}


def changed(**values):
    return lambda name, rows: [{**row, **{k: v for k, v in values.items() if k in row}} for row in rows]


@pytest.mark.parametrize(
    ("change", "tables", "message"),
    [
        (lambda name, rows: rows[1:], {table.name for table in GOLD_TABLES}, "is missing"),
        (lambda name, rows: [*rows, rows[0]], {table.name for table in GOLD_TABLES}, "repeated keys"),
        (changed(currency="EUR"), {t.name for t in GOLD_TABLES if "currency" in t.keys}, "is unexpected"),
        (changed(net_amount=Decimal("0.01")), {"daily_sales"}, "net_amount: expected"),
        (changed(units=0), {"product_sales"}, "units: expected"),
        (changed(late=None), {"delivery_performance"}, "late: expected"),
    ],
)
def test_every_difference_is_reported(change, tables, message):
    found = problems(FakeSource(), FakeLake(change))
    assert set(found) == tables
    assert all(message in problem for problem in found.values())


def test_a_cent_is_a_difference_and_the_rounding_of_an_average_is_not():
    def shift(cents):
        return lambda _, rows: [
            {**row, "average_order_value": Decimal(row["average_order_value"]) + Decimal(cents)}
            if row.get("average_order_value") is not None
            else row
            for row in rows
        ]

    assert problems(FakeSource(), FakeLake(shift("0.005"))) == {}
    assert set(problems(FakeSource(), FakeLake(shift("0.01")))) == {"daily_sales"}


def test_an_empty_source_and_a_missing_table_are_failures():
    empty = FakeSource({name: [] for name in ROWS})
    assert set(problems(empty, FakeLake())) == {table.name for table in GOLD_TABLES}

    class NoLake:
        def gold(self, name):
            raise FileNotFoundError(name)

    assert set(problems(FakeSource(), NoLake())) == {table.name for table in GOLD_TABLES}
