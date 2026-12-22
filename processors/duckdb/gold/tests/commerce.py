"""Hand-made silver rows for the queries in airflow/dags/domains/commerce/gold/."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa

QUERIES = Path(__file__).resolve().parents[4] / "airflow/dags/domains/commerce/gold"
MONEY = pa.decimal128(12, 2)
TIME = pa.timestamp("us", tz="UTC")
SCHEMAS = {
    "orders": pa.schema(
        {
            "order_id": pa.int64(),
            "status": pa.string(),
            "channel": pa.string(),
            "currency": pa.string(),
            "ship_to_country": pa.string(),
            "subtotal": MONEY,
            "discount_total": MONEY,
            "shipping_total": MONEY,
            "tax_total": MONEY,
            "placed_at": TIME,
        }
    ),
    "order_items": pa.schema(
        {
            "order_id": pa.int64(),
            "product_id": pa.int64(),
            "quantity": pa.int32(),
            "unit_price": MONEY,
            "discount_amount": MONEY,
        }
    ),
    "refunds": pa.schema(
        {"order_id": pa.int64(), "amount": MONEY, "status": pa.string(), "processed_at": TIME}
    ),
    "products": pa.schema(
        {"product_id": pa.int64(), "sku": pa.string(), "name": pa.string(), "category_id": pa.int32()}
    ),
    "categories": pa.schema(
        {"category_id": pa.int32(), "parent_category_id": pa.int32(), "name": pa.string()}
    ),
    "shipments": pa.schema(
        {
            "warehouse_id": pa.int64(),
            "carrier": pa.string(),
            "shipped_at": TIME,
            "delivered_at": TIME,
            "estimated_delivery_on": pa.date32(),
        }
    ),
    "warehouses": pa.schema({"warehouse_id": pa.int64(), "warehouse_code": pa.string(), "name": pa.string()}),
}


def at(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.UTC)


def day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


class Shop:
    """Silver tables filled row by row; `query` runs the SQL file of a gold table on them."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {name: [] for name in SCHEMAS}
        self.rows["categories"] += [
            {"category_id": 1, "parent_category_id": None, "name": "Toys"},
            {"category_id": 2, "parent_category_id": 1, "name": "Puzzles"},
        ]
        self.rows["products"] += [
            {"product_id": 7, "sku": "TOY-000007", "name": "Cube", "category_id": 2},
            {"product_id": 8, "sku": "TOY-000008", "name": "Ball", "category_id": 1},
        ]
        self.rows["warehouses"].append({"warehouse_id": 1, "warehouse_code": "SP1", "name": "Main"})

    def order(self, order_id: int, placed_at: str, *items: tuple[int, int, str, str], **values: Any) -> None:
        """`items` are (product, quantity, unit price, line discount); the subtotal is their sum."""
        subtotal = Decimal(0)
        for product_id, quantity, price, discount in items:
            subtotal += quantity * Decimal(price) - Decimal(discount)
            self.rows["order_items"].append(
                {
                    "order_id": order_id,
                    "product_id": product_id,
                    "quantity": quantity,
                    "unit_price": Decimal(price),
                    "discount_amount": Decimal(discount),
                }
            )
        order = {
            "order_id": order_id,
            "status": "delivered",
            "channel": "web",
            "currency": "BRL",
            "ship_to_country": "BR",
            "subtotal": subtotal,
            "discount_total": "0",
            "shipping_total": "0",
            "tax_total": "0",
            "placed_at": at(placed_at),
            **values,
        }
        amounts = ("subtotal", "discount_total", "shipping_total", "tax_total")
        self.rows["orders"].append({**order, **{name: Decimal(order[name]) for name in amounts}})

    def refund(self, order_id: int, amount: str, processed_at: str | None, status: str = "processed") -> None:
        moment = None if processed_at is None else at(processed_at)
        self.rows["refunds"].append(
            {"order_id": order_id, "amount": Decimal(amount), "status": status, "processed_at": moment}
        )

    def shipment(self, shipped: str | None, delivered: str | None, estimated: str | None) -> None:
        self.rows["shipments"].append(
            {
                "warehouse_id": 1,
                "carrier": "ups",
                "shipped_at": shipped and at(shipped),
                "delivered_at": delivered and at(delivered),
                "estimated_delivery_on": estimated and day(estimated),
            }
        )

    def query(self, table: str, change: tuple[str, str] | None = None) -> pa.Table:
        """`change` breaks the SQL on purpose: (right text, wrong text)."""
        sql = (QUERIES / f"{table}.sql").read_text()
        if change is not None:
            assert change[0] in sql, f"{change[0]!r} is no longer in {table}.sql: update this test"
            sql = sql.replace(*change)
        with duckdb.connect(":memory:") as con:
            # Not UTC on purpose: a query that forgets the time zone gives the wrong day here.
            con.execute("SET TimeZone = 'America/Sao_Paulo'")
            for name, rows in self.rows.items():
                con.register(name, pa.Table.from_pylist(rows, SCHEMAS[name]))
            return con.sql(sql).to_arrow_table()
