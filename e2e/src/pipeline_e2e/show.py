"""Print the lake for people: the steps of the demo (demo/demo.sh, docs/demo.md)."""

from __future__ import annotations

import os
from contextlib import suppress

import duckdb
import pyarrow.dataset as ds

from pipeline_e2e.datasets import DATASETS
from pipeline_e2e.gold_check import GOLD_TABLES
from pipeline_e2e.lake_check import Lake

LINE_WIDTH = 200

# The sums over channel and country keep the rules of docs/business-rules.md: money is only added
# up within a currency, and the average is calculated again from the sums.
GOLD_QUERIES = {
    "Sales per day and currency, the last 7 days with an order (daily_sales)": """
        SELECT day, currency, sum(orders)::int AS orders, sum(cancelled_orders)::int AS cancelled,
               sum(gross_amount)::decimal(18, 2) AS gross, sum(discount_amount)::decimal(18, 2) AS discount,
               sum(refund_amount)::decimal(18, 2) AS refunds, sum(net_amount)::decimal(18, 2) AS net,
               ((sum(gross_amount) - sum(discount_amount)) / nullif(sum(orders), 0))::decimal(18, 2)
                   AS average_order
        FROM daily_sales
        WHERE day IN (SELECT DISTINCT day FROM daily_sales WHERE orders > 0 ORDER BY day DESC LIMIT 7)
        GROUP BY day, currency ORDER BY day DESC, currency""",
    "The last 3 days with a refund (daily_sales)": """
        SELECT day, currency, sum(orders)::int AS orders, sum(gross_amount)::decimal(18, 2) AS gross,
               sum(discount_amount)::decimal(18, 2) AS discount,
               sum(refund_amount)::decimal(18, 2) AS refunds, sum(net_amount)::decimal(18, 2) AS net
        FROM daily_sales GROUP BY day, currency HAVING refunds > 0 ORDER BY day DESC, currency LIMIT 3""",
    "The products that sold best in the last 30 days (product_sales)": """
        SELECT currency, sku, category, sum(units)::int AS units, sum(item_net_amount)::decimal(18, 2) AS net
        FROM product_sales
        WHERE day > (SELECT max(day) FROM product_sales) - 30
        GROUP BY currency, sku, category
        QUALIFY row_number() OVER (PARTITION BY currency ORDER BY net DESC, sku) <= 5
        ORDER BY currency, net DESC, sku""",
    "Deliveries that arrived, by carrier, all months (delivery_performance)": """
        SELECT carrier, sum(shipments)::int AS shipments, sum(delivered)::int AS delivered,
               sum(on_time)::int AS on_time, sum(late)::int AS late,
               round(100 * sum(on_time) / nullif(sum(on_time) + sum(late), 0), 1) AS percent_on_time
        FROM delivery_performance GROUP BY carrier ORDER BY carrier""",
}

# The columns that show why; every column of the other tables.
REJECTED_COLUMNS = {
    "orders": "order_id, order_number, status, placed_at::timestamp(0) AS placed_at, currency, subtotal, "
    "shipping_total, tax_total, discount_total, grand_total"
}

QUALITY_QUERIES = {
    "Each run": """
        SELECT run_id, min(started_at)::timestamp(0) AS started, count(DISTINCT target) AS tables,
               count(*) AS checks, count(*) FILTER (violations > 0) AS checks_violated,
               string_agg(DISTINCT status, ', ') AS status
        FROM quality GROUP BY run_id ORDER BY started DESC LIMIT 5""",
    "The rules that found something, newest run first": """
        SELECT started_at::timestamp(0) AS started, split_part(target, '/', -1) AS table_name, rule, action,
               violations, rows_in, rows_out, status
        FROM quality WHERE violations > 0 ORDER BY started_at DESC, table_name, rule LIMIT 20""",
}


def show_gold() -> None:
    lake = Lake(os.environ)
    tables = {name: lake.dataset(f"gold/commerce/{name}") for name in (table.name for table in GOLD_TABLES)}
    _show(tables, GOLD_QUERIES)


def show_quality() -> None:
    """The results of both layers have the same columns; gold has none when its jobs did not run."""
    lake = Lake(os.environ)
    layers = [lake.dataset("quality/silver")]
    with suppress(FileNotFoundError):
        layers.append(lake.dataset("quality/gold"))
    _show({"quality": ds.dataset(layers)}, QUALITY_QUERIES)


def show_quarantine() -> None:
    """The rejected rows of every table; a table without files had none in its last run."""
    lake = Lake(os.environ)
    found = False
    for table in DATASETS:
        try:
            rejected = lake.dataset(f"quarantine/commerce/{table.name}")
        except FileNotFoundError:
            continue
        found = True
        columns = REJECTED_COLUMNS.get(table.name, "*")
        query = f"SELECT _rejection_reason, {columns} FROM rejected ORDER BY {table.key} LIMIT 20"
        _show({"rejected": rejected}, {f"Rejected rows of {table.name}": query})
    if not found:
        print("The quarantine is empty: the last run rejected no row.")


def _show(tables: dict[str, ds.Dataset], queries: dict[str, str]) -> None:
    connection = duckdb.connect()
    for name, table in tables.items():
        connection.register(name, table)
    for title, query in queries.items():
        print(f"\n{title}")
        connection.sql(query).show(max_width=LINE_WIDTH, max_rows=30)
