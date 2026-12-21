"""Catalogue of every table: database, primary key, temperature, load order.

``temperature`` says how the workload treats the table:

* ``hot``  -- written continuously by the workload (CDC candidates);
* ``warm`` -- written occasionally (price changes, customer edits, POs);
* ``cold`` -- reference data, written by the seed and rarely afterwards.

The order of each tuple is the foreign-key load order (parents first).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TableInfo:
    db: str  # "postgres" | "mysql"
    name: str  # schema-qualified for postgres ("sales.orders"), bare for mysql
    pk: str
    temperature: str
    description: str

    @property
    def short(self) -> str:
        return self.name.split(".")[-1]


PG_TABLES: tuple[TableInfo, ...] = (
    TableInfo(
        "postgres", "crm.customers", "customer_id", "warm", "Registered customers; soft delete via deleted_at"
    ),
    TableInfo("postgres", "crm.addresses", "address_id", "warm", "Billing/shipping addresses per customer"),
    TableInfo("postgres", "sales.categories", "category_id", "cold", "Two-level product category tree"),
    TableInfo("postgres", "sales.products", "product_id", "cold", "Catalogue; sku is the cross-database key"),
    TableInfo(
        "postgres",
        "sales.product_prices",
        "price_id",
        "warm",
        "Price history per product and currency (SCD2)",
    ),
    TableInfo(
        "postgres", "sales.orders", "order_id", "hot", "Sales orders; order_id/order_number are cross-db keys"
    ),
    TableInfo(
        "postgres",
        "sales.order_items",
        "order_item_id",
        "hot",
        "Order lines (hard-deleted when a pending order is edited)",
    ),
    TableInfo(
        "postgres", "sales.payments", "payment_id", "hot", "Payment attempts and their status transitions"
    ),
    TableInfo("postgres", "sales.refunds", "refund_id", "hot", "Refund requests and their processing"),
)

MYSQL_TABLES: tuple[TableInfo, ...] = (
    TableInfo("mysql", "warehouses", "warehouse_id", "cold", "Fulfilment centres (BR and US)"),
    TableInfo(
        "mysql", "suppliers", "supplier_id", "cold", "Suppliers; soft delete via is_deleted/deleted_at"
    ),
    TableInfo(
        "mysql",
        "supplier_products",
        "supplier_product_id",
        "cold",
        "Which supplier sells which SKU, at what cost",
    ),
    TableInfo("mysql", "inventory", "inventory_id", "hot", "Stock level per (warehouse, sku)"),
    TableInfo(
        "mysql",
        "stock_movements",
        "movement_id",
        "hot",
        "Append-only stock ledger; sums to inventory.quantity_on_hand",
    ),
    TableInfo(
        "mysql",
        "purchase_orders",
        "po_id",
        "warm",
        "Replenishment orders to suppliers (drafts are hard-deleted)",
    ),
    TableInfo("mysql", "purchase_order_lines", "po_line_id", "warm", "Purchase order lines"),
    TableInfo(
        "mysql",
        "shipments",
        "shipment_id",
        "hot",
        "Outbound shipments; reference Postgres orders by id and number",
    ),
    TableInfo(
        "mysql", "shipment_events", "event_id", "hot", "Carrier tracking events (duplicates on purpose)"
    ),
)

ALL_TABLES: tuple[TableInfo, ...] = PG_TABLES + MYSQL_TABLES


def table(name: str) -> TableInfo:
    for t in ALL_TABLES:
        if t.name == name:
            return t
    raise KeyError(name)
