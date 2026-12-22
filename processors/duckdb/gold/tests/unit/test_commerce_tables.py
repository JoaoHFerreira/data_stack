"""The gold tables of the commerce pipeline against docs/business-rules.md.

Each check below is a function of a `change` to the SQL. It runs twice: with the SQL as it is, and
with the mistake it is there to catch, which must make it fail.
"""

from decimal import Decimal

import pyarrow as pa
import pytest

from commerce import QUERIES, Shop, day

MONEY = pa.decimal128(18, 2)


def rows(table, key):
    return {tuple(row[column] for column in key): row for row in table.to_pylist()}


def daily(shop, change=None):
    """Rows of daily_sales by day; the shops in these tests sell in one currency, channel and country."""
    table = shop.query("daily_sales", change)
    by_day = {row["day"]: row for row in table.to_pylist()}
    assert len(by_day) == table.num_rows
    return by_day


def measures(row):
    names = ("orders", "cancelled_orders", "gross_amount", "discount_amount", "refund_amount", "net_amount")
    return tuple(row[name] for name in names)


def money(*values):
    return tuple(Decimal(value) for value in values)


def check_cancelled_orders_are_not_sales(change=None):
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "100.00", "0"))
    # Paid, cancelled, and the money given back: none of it is a sale, so none of it is a refund.
    shop.order(2, "2026-05-10T13:00", (7, 5, "10.00", "0"), status="cancelled")
    shop.refund(2, "50.00", "2026-05-11T09:00")
    assert {key: measures(row) for key, row in daily(shop, change).items()} == {
        day("2026-05-10"): (1, 1, *money("100.00", "0", "0", "100.00")),
    }


def check_cancelled_orders_sell_no_units(change=None):
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "100.00", "0"))
    shop.order(2, "2026-05-10T13:00", (7, 5, "10.00", "0"), status="cancelled")
    assert [row["units"] for row in shop.query("product_sales", change).to_pylist()] == [1]


def check_a_refund_counts_on_its_own_day(change=None):
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "100.00", "0"), status="refunded")
    shop.refund(1, "100.00", "2026-07-02T09:00")
    result = daily(shop, change)
    assert {key: measures(row) for key, row in result.items()} == {
        day("2026-05-10"): (1, 0, *money("100.00", "0", "0", "100.00")),
        # A day with refunds and no order has a row, and its net is negative.
        day("2026-07-02"): (0, 0, *money("0", "0", "100.00", "-100.00")),
    }
    assert result[day("2026-07-02")]["average_order_value"] is None


def check_days_are_utc_days(change=None):
    shop = Shop()
    shop.order(1, "2026-05-31T23:59:59.999999", (7, 1, "10.00", "0"))
    shop.order(2, "2026-06-01T00:00", (7, 1, "20.00", "0"))
    shop.refund(1, "1.00", "2026-06-30T23:59:59")
    shop.refund(2, "2.00", "2026-07-01T00:00")
    assert {key: row["net_amount"] for key, row in daily(shop, change).items()} == {
        day("2026-05-31"): Decimal("10.00"),
        day("2026-06-01"): Decimal("20.00"),
        day("2026-06-30"): Decimal("-1.00"),
        day("2026-07-01"): Decimal("-2.00"),
    }


def check_product_days_are_utc_days(change=None):
    shop = Shop()
    shop.order(1, "2026-05-31T23:59:59.999999", (7, 1, "10.00", "0"))
    shop.order(2, "2026-06-01T00:00", (7, 1, "20.00", "0"))
    result = shop.query("product_sales", change).to_pylist()
    assert {row["day"]: row["item_net_amount"] for row in result} == {
        day("2026-05-31"): Decimal("10.00"),
        day("2026-06-01"): Decimal("20.00"),
    }


def check_months_are_utc_months(change=None):
    shop = Shop()
    shop.shipment("2026-05-31T23:59:59.999999", None, "2026-06-05")
    shop.shipment("2026-06-01T00:00", None, "2026-06-05")
    result = shop.query("delivery_performance", change).to_pylist()
    assert sorted(row["month"] for row in result) == [day("2026-05-01"), day("2026-06-01")]


def check_money_counts_once_with_many_items_and_refunds(change=None):
    shop = Shop()
    items = [(7, 2, "50.00", "5.00"), (8, 1, "30.00", "0"), (8, 3, "10.00", "0")]
    # Items 95 + 30 + 30 = 155; coupon 15, shipping 12, tax 8: the customer pays 160.
    amounts = {"discount_total": "15.00", "shipping_total": "12.00", "tax_total": "8.00"}
    shop.order(1, "2026-05-10T12:00", *items, **amounts)
    shop.refund(1, "30.00", "2026-05-10T18:00")
    shop.refund(1, "10.00", "2026-05-10T19:00")
    result = daily(shop, change)
    assert measures(result[day("2026-05-10")]) == (1, 0, *money("180.00", "20.00", "40.00", "120.00"))
    assert result[day("2026-05-10")]["average_order_value"] == Decimal("160.00")


COUNT_CANCELLED = (
    "WHEN status IN ('pending', 'cancelled') THEN status",
    "WHEN status = 'cancelled' THEN 'sale' WHEN status = 'pending' THEN status",
)
JOIN_ITEMS = "JOIN order_items USING (order_id)"
ORDERS_JOINED_TO_ITEMS = ("LEFT JOIN line_discounts", f"LEFT {JOIN_ITEMS} LEFT JOIN line_discounts")
REFUNDS_JOINED_TO_ITEMS = ("JOIN classified_orders AS o", f"{JOIN_ITEMS} JOIN classified_orders AS o")
CHECKS = [
    (check_cancelled_orders_are_not_sales, COUNT_CANCELLED),
    (check_cancelled_orders_are_not_sales, ("AND o.kind = 'sale'", "")),
    (check_cancelled_orders_sell_no_units, ("WHERE s.is_sale", "")),
    (check_a_refund_counts_on_its_own_day, ("r.processed_at AT", "o.placed_at AT")),
    (check_days_are_utc_days, ("o.placed_at AT TIME ZONE 'UTC'", "o.placed_at")),
    (check_days_are_utc_days, ("r.processed_at AT TIME ZONE 'UTC'", "r.processed_at")),
    (check_product_days_are_utc_days, (" AT TIME ZONE 'UTC'", "")),
    (check_months_are_utc_months, ("shipped_at AT TIME ZONE 'UTC'", "shipped_at")),
    (check_money_counts_once_with_many_items_and_refunds, ORDERS_JOINED_TO_ITEMS),
    (check_money_counts_once_with_many_items_and_refunds, REFUNDS_JOINED_TO_ITEMS),
]  # fmt: skip


@pytest.mark.parametrize("check", dict.fromkeys(check for check, _ in CHECKS), ids=lambda c: c.__name__)
def test_rule(check):
    check()


@pytest.mark.parametrize(("check", "mistake"), CHECKS, ids=lambda value: getattr(value, "__name__", "wrong"))
def test_the_rule_catches_the_mistake(check, mistake):
    with pytest.raises(AssertionError) as caught:
        check(mistake)
    assert "update this test" not in str(caught.value)


def test_currencies_channels_and_countries_are_never_added_up():
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "10.00", "0"))
    shop.order(2, "2026-05-10T12:00", (7, 1, "20.00", "0"), currency="USD", ship_to_country="US")
    shop.order(3, "2026-05-10T12:00", (7, 1, "40.00", "0"), channel="mobile_app")
    result = rows(shop.query("daily_sales"), ("currency", "channel", "country"))
    assert {key: row["net_amount"] for key, row in result.items()} == {
        ("BRL", "web", "BR"): Decimal("10.00"),
        ("USD", "web", "US"): Decimal("20.00"),
        ("BRL", "mobile_app", "BR"): Decimal("40.00"),
    }
    products = rows(shop.query("product_sales"), ("currency", "product_id"))
    assert {key: row["item_net_amount"] for key, row in products.items()} == {
        ("BRL", 7): Decimal("50.00"),
        ("USD", 7): Decimal("20.00"),
    }


def test_pending_orders_and_unfinished_refunds_do_not_count():
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "10.00", "0"), status="paid")
    shop.order(2, "2026-05-11T12:00", (7, 1, "10.00", "0"), status="pending")
    for status in ("requested", "approved", "rejected"):
        shop.refund(1, "3.00", None, status)
    assert {key: measures(row) for key, row in daily(shop).items()} == {
        day("2026-05-10"): (1, 0, *money("10.00", "0", "0", "10.00")),
    }
    assert [row["day"] for row in shop.query("product_sales").to_pylist()] == [day("2026-05-10")]


@pytest.mark.parametrize("table", ["daily_sales", "product_sales"])
def test_an_unknown_order_status_stops_the_job(table):
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "10.00", "0"), status="on_hold")
    with pytest.raises(Exception, match="unknown order status: on_hold"):
        shop.query(table)


def test_an_order_without_items_keeps_its_money():
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", subtotal="25.00")
    assert measures(daily(shop)[day("2026-05-10")])[2:] == money("25.00", "0", "0", "25.00")
    assert shop.query("product_sales").num_rows == 0


def test_product_measures_and_categories():
    shop = Shop()
    coupon = {"discount_total": "15.00", "shipping_total": "12.00"}
    shop.order(1, "2026-05-10T12:00", (7, 2, "50.00", "5.00"), (8, 1, "30.00", "0"), **coupon)
    shop.order(2, "2026-05-10T15:00", (7, 1, "50.00", "0"), (99, 1, "1.00", "0"))
    result = rows(shop.query("product_sales"), ("product_id",))
    cube, ball, unknown = result[7,], result[8,], result[99,]
    assert (cube["units"], cube["item_gross_amount"]) == (3, Decimal("150.00"))
    assert (cube["item_discount_amount"], cube["item_net_amount"]) == money("5.00", "145.00")
    assert (cube["sku"], cube["category"], cube["parent_category"]) == ("TOY-000007", "Puzzles", "Toys")
    assert (ball["category"], ball["parent_category"]) == ("Toys", None)
    # A product that is not in silver yet keeps its money.
    assert (unknown["sku"], unknown["category"], unknown["units"]) == (None, None, 1)


def test_delivery_measures():
    shop = Shop()
    shop.shipment("2026-05-01T00:00", "2026-05-03T00:00", "2026-05-03")  # 2 days, on the promised day
    shop.shipment("2026-05-01T00:00", "2026-05-05T12:00", "2026-05-05")  # 4.5 days, on the promised day
    shop.shipment("2026-05-01T00:00", "2026-05-11T00:00", "2026-05-10")  # 10 days, one day late
    shop.shipment("2026-05-01T00:00", "2026-05-02T00:00", None)  # 1 day, no promised day
    shop.shipment("2026-05-31T20:00", None, "2026-06-05")  # on its way
    shop.shipment(None, None, None)  # still in the warehouse
    (row,) = shop.query("delivery_performance").to_pylist()
    counts = ("shipments", "delivered", "on_time", "late")
    assert tuple(row[name] for name in counts) == (5, 4, 2, 1)
    assert row["days_to_deliver_avg"] == pytest.approx(17.5 / 4)
    # Sorted 1, 2, 4.5, 10: position 0.95 * 3 = 2.85, so 4.5 + 0.85 * (10 - 4.5).
    assert row["days_to_deliver_p95"] == pytest.approx(9.175)
    assert (row["month"], row["warehouse_code"]) == (day("2026-05-01"), "SP1")


@pytest.mark.parametrize("table", sorted(path.stem for path in QUERIES.glob("*.sql")))
def test_counts_are_integers_and_money_is_decimal(table):
    """DuckDB adds up integers as HUGEINT, which a Parquet file stores as something else."""
    shop = Shop()
    shop.order(1, "2026-05-10T12:00", (7, 1, "10.00", "0"))
    shop.shipment("2026-05-01T00:00", "2026-05-03T00:00", "2026-05-03")
    schema = shop.query(table).schema
    expected = {"units": pa.int64(), "average_order_value": MONEY, "day": pa.date32(), "month": pa.date32()}
    for field in schema:
        if field.name.endswith("_amount"):
            assert field.type == MONEY, field.name
        elif field.name in ("orders", "cancelled_orders", "shipments", "delivered", "on_time", "late"):
            assert field.type == pa.int64(), field.name
        elif field.name in expected:
            assert field.type == expected[field.name], field.name
    assert not [field.name for field in schema if str(field.type).startswith("decimal128(38")]
