# Business rules

What the numbers in the gold tables mean. This page is the only place for these definitions: SQL,
other documents, dashboards and questions about a number link here. The one-line descriptions of the
columns, for tools, are in [analytics/](../analytics/README.md).

A gold table or a dashboard follows this page. **Changing a rule needs the owner**, and changes this
page, the SQL and its tests in the same pull request. The tables are built by
[lake_daily.yaml](../airflow/dags/domains/commerce/lake_daily.yaml) from the queries in
[airflow/dags/domains/commerce/gold/](../airflow/dags/domains/commerce/gold/); the tests that break
when a query breaks a rule are in
[test_commerce_tables.py](../processors/duckdb/gold/tests/unit/test_commerce_tables.py).

## Decided by the owner

Decided on 2026-12-22, for every table, now and later.

### 1. A cancelled order is not a sale

It is in no sales measure: orders, units, gross, discount, net, average order value. It is only
counted in a column of its own, `cancelled_orders`.

> 10 May: one order of 100.00 is delivered, one of 50.00 is cancelled. The day has `orders` 1,
> `cancelled_orders` 1, `gross_amount` 100.00 and `average_order_value` 100.00.

### 2. A refund counts on the day of the refund

Not on the day of the order, so a refund never changes a day that has passed.

> An order of 100.00 is placed on 10 May and refunded on 2 July. 10 May keeps `net_amount` 100.00.
> 2 July gets `refund_amount` 100.00 and `net_amount` -100.00.

So a day can have refunds and no orders. **It has a row, and its net is negative. That is correct.**

### 3. Days and months are UTC

Always, for all tables. There are no local time zones.

> An order placed at 22:30 on 31 May in São Paulo (UTC-3) was placed at 01:30 UTC on 1 June. It
> counts on 1 June, and in June.

## Defined for synthetic data

The three rules leave questions open. On 2026-12-28 the owner asked Claude to read these questions and define the
answers, because all data is synthetic for now. The answers are what the tables do today. **Before real data arrives,
somebody who knows the business confirms them.** Until then, changing one still needs the owner.

### Orders and refunds

| Question | Answer |
|---|---|
| Which statuses are a sale? | `paid`, `processing`, `shipped`, `delivered` and `refunded`. A refunded order was a sale; the refund is counted by itself |
| And an order that is not paid yet? | `pending` is in no column. It counts, on the day it was placed, when it is paid |
| And a status nobody has defined? | the job stops with an error, and the table stays as it was |
| Which date is the day of the order? | `placed_at`, not the day of the payment |
| Which refunds count? | only those with status `processed`: the money went back. `requested`, `approved` and `rejected` do not count |
| Which date is the day of the refund? | `processed_at`, not `requested_at` |
| An order is cancelled after it was paid? | it leaves the sales of the day it was placed, **so that past day changes**, and counts in `cancelled_orders` of that same day |
| And the refund of a cancelled order? | it is not in `refund_amount`. The sale is already out; taking the refund off too would subtract it twice |
| A processed refund without a date? | silver puts it in the [quarantine](../airflow/README.md#rejected-rows). It is not in gold until the source has the date |
| Orders in two currencies? | never added up and never converted: the currency is part of the key of every table with money. A refund has the currency of its order |

### `daily_sales`: one row per day, currency, channel and country

| Column | Meaning |
|---|---|
| `orders`, `cancelled_orders` | orders placed on that day, by the rules above |
| `gross_amount` | what the customers would have paid without any discount: items at full price, **plus shipping and tax** |
| `discount_amount` | discounts on the items plus the coupon on the order |
| `refund_amount` | refunds processed on that day, whenever their order was placed |
| `net_amount` | `gross_amount` - `discount_amount` - `refund_amount` |
| `average_order_value` | (`gross_amount` - `discount_amount`) / `orders`, so before refunds. Empty on a day without orders |

Shipping and tax are inside because a refund gives them back too, and the source does not say which
part of a refund they are. `country` is the country the order ships to. An order without items
counts with the amounts of the order itself.

> Items at full price 180.00, item discounts 5.00, coupon 15.00, shipping 12.00, tax 8.00: gross is
> 200.00, discount 20.00, and the customer pays 180.00.

### `product_sales`: one row per day, currency and product

| Column | Meaning |
|---|---|
| `units` | units ordered |
| `item_gross_amount` | units × unit price |
| `item_discount_amount` | discounts on those items |
| `item_net_amount` | the difference |
| `category`, `parent_category` | those of the product **today**, also for old sales |

Shipping, tax, coupons and refunds belong to an order, not to a product, so they are **not** in this
table. The `item_` names say so: these amounts do not add up to those of `daily_sales`.

### `delivery_performance`: one row per month, warehouse and carrier

| Column | Meaning |
|---|---|
| month | that of `shipped_at`. A shipment that has not left the warehouse is not counted |
| `shipments`, `delivered` | shipments that left in that month, and those of them that have arrived |
| `on_time` | arrived on or before the day of `estimated_delivery_on`, comparing UTC days |
| `late` | arrived after that day |
| `days_to_deliver_avg`, `days_to_deliver_p95` | days from `shipped_at` to `delivered_at`, with decimals, of the shipments that have arrived. 95% of them took at most the second number (interpolated between two shipments) |

A shipment that arrived without an estimated day is in `delivered`, but not in `on_time` or `late`:
the share on time is `on_time` / (`on_time` + `late`). A shipment that is overdue and still on its
way is not `late` until it arrives, so **the last months still change** and look better than they are.

### All tables

- Each run builds the whole table again from silver, so a correction in the source reaches past days.
- The current day is only complete in the run after it ends.
- A day, product or month in which nothing happened has no row.
- A row that silver rejects is not in gold, and neither is an item or a refund whose order was rejected.
