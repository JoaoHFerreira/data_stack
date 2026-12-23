# OLTP simulator — the source systems of "Lumen Retail"

`oltp_simulator/` is the realistic **source system** the whole data stack is developed and
demoed against: a fictional mid-size retailer whose systems are split across **two
databases**, like real companies:

| Database | Engine | Owner team | Holds |
|---|---|---|---|
| `commerce` | PostgreSQL 16 (schemas `crm`, `sales`) | E-commerce platform | customers, addresses, catalogue, prices, orders, payments, refunds |
| `operations` | MySQL 8.0 (InnoDB, utf8mb4) | Logistics / WMS | suppliers, warehouses, inventory, stock ledger, purchase orders, shipments, carrier events |

The two databases share **business keys only** (product SKUs, order ids/numbers), never
foreign keys — so joining them is a real downstream problem, exactly as in production.

It provides:

1. **Schema** for both databases (`oltp-sim schema apply|drop`, idempotent), with proper
   native types, PKs, FKs, indexes and `updated_at` maintenance (Postgres trigger, MySQL `ON UPDATE`).
2. **Seed**: a deterministic one-year history (Faker, `pt_BR` + `en_US`) with a scale factor,
   consistent across both databases, bulk-loaded with `COPY` / multi-row `INSERT` / `LOAD DATA`.
3. **Workload**: a long-running process producing realistic OLTP traffic (inserts, updates
   *and* hard deletes in both databases) at a configurable rate — the input for Debezium CDC.
4. **Checks**: cross-database invariants (`oltp-sim stats --check`).
5. **Docker compose** with Postgres (`wal_level=logical`) on `:15432` and MySQL (binlog ROW/FULL,
   GTID) on `:13306`, ready for Debezium, plus the `oltp-simulator` image.

```
             ┌──────────────────────────── oltp-sim simulate (workload) ───────────────────────────┐
             ▼                                                                                      ▼
  PostgreSQL "commerce"  :15432                                                 MySQL "operations"  :13306
  crm.*, sales.*  (wal_level=logical, publication dbz_commerce)                (binlog ROW/FULL, GTID, server-id 1)
     │                    │                                                        │                 │
     │ Debezium (pgoutput)│ bronze extractors (spark/duckdb/rust, JDBC)            │ Debezium        │ bronze extractors
     ▼                    ▼                                                        ▼                 ▼
                         Kafka → Delta silver (cdc/)          Parquet lake → silver curation (processors/*/silver)
```

---

## Contents

- [Quickstart](#quickstart)
- [The data model](#the-data-model) — ER diagrams, cross-database keys, table catalogue
- [Intentional data-quality issues](#intentional-data-quality-issues)
- [Workload scenarios and mix](#workload-scenarios-and-mix)
- [CLI reference](#cli-reference) · [Configuration reference](#configuration-reference)
- [Connecting bronze extractors and Debezium](#connecting-bronze-extractors-and-debezium)
- [Development and tests](#development-and-tests) (Makefile targets)
- [Deployment requirements](#deployment-requirements)
- [Troubleshooting](#troubleshooting)

---

## Quickstart

```bash
cd oltp_simulator
cp .env.example .env                              # change the placeholder passwords

docker compose up -d --wait                       # Postgres :15432 + MySQL :13306
docker compose --profile seed run --rm seed       # schema + seed at scale 1 (~55k rows, ~5 s)
docker compose --profile simulate up -d           # continuous workload (OLTP_SIM_RATE tx/s, default 5)
docker compose logs -f simulator                  # progress line every 10 s

# from the host (needs `uv sync` once)
export OLTP_PG_PASSWORD=change-me-pg OLTP_MYSQL_PASSWORD=change-me-mysql
uv run oltp-sim stats --check                     # row counts, freshness, invariants

docker compose --profile simulate down -v         # stop everything and delete the data
```

`docker compose build` (or `make image IMAGE_TAG=latest`) builds `oltp-simulator:latest`.
Behind a TLS-intercepting proxy, see [Troubleshooting](#troubleshooting).

Without Docker, against any Postgres 16 / MySQL 8.0 you can create databases on:

```bash
uv sync
export OLTP_PG_HOST=localhost OLTP_PG_PORT=5432 OLTP_PG_USER=me OLTP_PG_PASSWORD=...
export OLTP_MYSQL_HOST=127.0.0.1 OLTP_MYSQL_PORT=3306 OLTP_MYSQL_USER=me OLTP_MYSQL_PASSWORD=...
uv run oltp-sim schema apply
uv run oltp-sim seed --scale 1
uv run oltp-sim simulate --rate 10 --duration 60
```

---

## The data model

### PostgreSQL `commerce`

```mermaid
erDiagram
    "crm.customers" ||--o{ "crm.addresses" : has
    "crm.customers" ||--o{ "sales.orders" : places
    "crm.addresses" |o--o{ "sales.orders" : "ships to / bills to"
    "sales.categories" |o--o{ "sales.categories" : parent
    "sales.categories" ||--o{ "sales.products" : groups
    "sales.products" ||--o{ "sales.product_prices" : "priced (SCD2)"
    "sales.products" ||--o{ "sales.order_items" : "sold as"
    "sales.orders" ||--|{ "sales.order_items" : contains
    "sales.orders" ||--o{ "sales.payments" : "paid by (attempts)"
    "sales.orders" ||--o{ "sales.refunds" : refunded
    "sales.payments" ||--o{ "sales.refunds" : "refunded from"

    "crm.customers" {
        bigint customer_id PK
        uuid customer_uuid UK
        text email UK "case-sensitive on purpose"
        text first_name
        text last_name
        text phone "nullable, mixed formats"
        text tax_id "CPF/CNPJ/EIN, nullable"
        date birth_date
        text locale "pt_BR | en_US"
        char2 country_code
        enum segment "consumer|smb|enterprise|vip"
        boolean marketing_opt_in
        int loyalty_points
        textarr tags
        jsonb preferences
        timestamptz deleted_at "soft delete"
        timestamptz created_at
        timestamptz updated_at
    }
    "crm.addresses" {
        bigint address_id PK
        bigint customer_id FK "ON DELETE CASCADE"
        enum address_type "billing|shipping"
        boolean is_default
        text street
        text city "case/accent variants"
        text state_code
        text postal_code
        char2 country_code
    }
    "sales.categories" {
        int category_id PK
        int parent_category_id FK
        char3 code "SKU prefix"
        text name
        text slug UK
    }
    "sales.products" {
        bigint product_id PK
        text sku UK "cross-db key AAA-000000"
        int category_id FK
        text name
        text brand
        numeric unit_weight_kg
        jsonb dimensions_cm
        jsonb attributes
        textarr tags
        boolean is_active
        date launched_on
        timestamptz deleted_at "soft delete"
    }
    "sales.product_prices" {
        bigint price_id PK
        bigint product_id FK
        char3 currency "BRL|USD"
        numeric list_price
        numeric sale_price
        timestamptz valid_from
        timestamptz valid_to "NULL = current"
    }
    "sales.orders" {
        bigint order_id PK "cross-db key"
        text order_number UK "cross-db key ORD-YYYY-NNNNNNNN"
        bigint customer_id FK
        enum status "pending|paid|processing|shipped|delivered|cancelled|refunded"
        enum channel
        char3 currency
        numeric subtotal
        numeric discount_total
        numeric shipping_total
        numeric tax_total
        numeric grand_total "CHECK = sub-disc+ship+tax"
        text coupon_code "messy case"
        text ship_to_city "address snapshot"
        timestamptz placed_at
        timestamptz paid_at
        timestamptz shipped_at
        timestamptz delivered_at
        timestamptz cancelled_at
        jsonb metadata
    }
    "sales.order_items" {
        bigint order_item_id PK
        bigint order_id FK "ON DELETE CASCADE"
        smallint line_number
        bigint product_id FK
        text sku
        int quantity
        numeric unit_price
        numeric discount_amount
        numeric line_total "CHECK = qty*price-disc"
    }
    "sales.payments" {
        bigint payment_id PK
        uuid payment_uuid UK
        bigint order_id FK
        smallint attempt
        enum method "credit_card|debit_card|pix|boleto|paypal|gift_card"
        enum status "pending|authorized|captured|failed|voided|refunded|partially_refunded"
        numeric amount
        numeric refunded_amount
        timestamptz authorized_at
        timestamptz captured_at
    }
    "sales.refunds" {
        bigint refund_id PK
        bigint order_id FK
        bigint payment_id FK
        numeric amount
        text reason "CHECK list"
        text status "requested|approved|processed|rejected"
        timestamptz requested_at
        timestamptz processed_at
    }
```

Every table also has `created_at timestamptz DEFAULT now()` and `updated_at timestamptz`,
maintained by the shared trigger `public.oltp_set_updated_at()` (bumped to
`statement_timestamp()` only when the row really changes).

### MySQL `operations`

```mermaid
erDiagram
    warehouses ||--o{ inventory : stocks
    warehouses ||--o{ stock_movements : records
    warehouses ||--o{ purchase_orders : receives
    warehouses ||--o{ shipments : ships
    suppliers ||--o{ supplier_products : offers
    suppliers ||--o{ purchase_orders : supplies
    purchase_orders ||--|{ purchase_order_lines : contains
    shipments ||--o{ shipment_events : tracked_by

    warehouses {
        int_unsigned warehouse_id PK
        varchar warehouse_code UK "BR-SP-01"
        varchar city
        char2 country_code
        varchar timezone
        tinyint1 is_active
    }
    suppliers {
        int_unsigned supplier_id PK
        varchar supplier_code UK
        varchar name "trailing spaces"
        varchar contact_email "case variants"
        decimal rating
        tinyint1 is_active
        tinyint1 is_deleted "soft delete"
        datetime6 deleted_at
        json metadata
    }
    supplier_products {
        int_unsigned supplier_product_id PK
        int_unsigned supplier_id FK
        varchar sku "-> commerce.sales.products.sku"
        decimal unit_cost "DECIMAL(12,4)"
        char3 currency
        tinyint1 is_preferred
    }
    inventory {
        bigint_unsigned inventory_id PK
        int_unsigned warehouse_id FK
        varchar sku "-> products.sku; UK(warehouse_id, sku)"
        int quantity_on_hand "= SUM(stock_movements)"
        int quantity_reserved "= qty of not-yet-shipped shipments"
        int reorder_point
        datetime6 last_counted_at
    }
    stock_movements {
        bigint_unsigned movement_id PK
        int_unsigned warehouse_id FK
        varchar sku
        enum movement_type "opening_balance|receipt|shipment|adjustment|return"
        int quantity "signed"
        enum reference_type
        varchar reference_code "po_number | order_number"
        datetime6 occurred_at
    }
    purchase_orders {
        bigint_unsigned po_id PK
        varchar po_number UK
        int_unsigned supplier_id FK
        int_unsigned warehouse_id FK
        enum status "draft|submitted|confirmed|received|cancelled"
        decimal total_amount
    }
    purchase_order_lines {
        bigint_unsigned po_line_id PK
        bigint_unsigned po_id FK "ON DELETE CASCADE"
        varchar sku
        int_unsigned quantity_ordered
        int_unsigned quantity_received
    }
    shipments {
        bigint_unsigned shipment_id PK
        varchar shipment_number UK
        bigint_unsigned order_id "-> commerce.sales.orders.order_id"
        varchar order_number "-> commerce.sales.orders.order_number"
        int_unsigned warehouse_id FK
        enum carrier
        enum status "created..delivered|cancelled"
        varchar tracking_code "NULL until shipped"
        json items "[{order_item_id, sku, quantity}]"
        datetime6 shipped_at
        datetime6 delivered_at
    }
    shipment_events {
        bigint_unsigned event_id PK
        bigint_unsigned shipment_id FK
        enum event_type
        datetime6 event_time
        varchar location "free text, inconsistent"
        json carrier_payload
    }
```

Every table has `created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6)` and
`updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)`. All
`DATETIME(6)` values are **UTC** (sessions use `time_zone='+00:00'`; the compose server too).

### Cross-database business keys

```mermaid
flowchart LR
    subgraph PG["PostgreSQL commerce"]
        P["sales.products.sku"]
        O["sales.orders.order_id + order_number"]
        OI["sales.order_items.order_item_id"]
    end
    subgraph MY["MySQL operations"]
        INV["inventory.sku"]
        SM["stock_movements.sku / reference_code"]
        SP["supplier_products.sku"]
        POL["purchase_order_lines.sku"]
        SH["shipments.order_id / order_number"]
        SHI["shipments.items[].order_item_id / sku"]
    end
    P --> INV & SM & SP & POL & SHI
    O --> SH
    O -- "order_number (sales_order / customer_return)" --> SM
    OI --> SHI
```

No foreign keys cross the boundary. The seed and the workload guarantee the keys resolve
(see [invariants](#invariants-checked-by-stats---check)); products are never hard-deleted
(only soft-deleted), orders are never deleted, so the references stay valid forever.

### Table catalogue

Rows at `--scale 1` (seed 42) — counts scale linearly (`--scale 10` ≈ 550k rows); warehouses
grow with √scale, categories are fixed. *Growth* is what the default workload adds per
1,000 committed transactions (measured).

| Database | Table | Temp. | Rows @ scale 1 | Growth / 1k tx | Written by the workload |
|---|---|---|---:|---:|---|
| postgres | `crm.customers` | warm | 1,000 | ~+50 | insert (signup), update (profile), **hard delete** (erasure) |
| postgres | `crm.addresses` | warm | 1,734 | ~+80 | insert, **hard delete**, cascade delete |
| postgres | `sales.categories` | cold | 40 | 0 | — |
| postgres | `sales.products` | cold | 300 | 0 | update (attributes, soft delete) |
| postgres | `sales.product_prices` | warm | 1,018 | ~+40 | SCD2: update (close) + insert (open) |
| postgres | **`sales.orders`** | hot | 3,000 | ~+280 | insert, status updates, totals updates |
| postgres | **`sales.order_items`** | hot | 5,900 | ~+530 | insert, update (qty), **hard delete** (order edit) |
| postgres | **`sales.payments`** | hot | 3,115 | ~+290 | insert (attempts), status updates |
| postgres | **`sales.refunds`** | hot | 177 | ~+35 | insert, status updates |
| mysql | `warehouses` | cold | 6 | 0 | — |
| mysql | `suppliers` | cold | 30 | 0 | — |
| mysql | `supplier_products` | cold | 487 | 0 | — |
| mysql | **`inventory`** | hot | 1,387 | ~0 (updates) | update on every stock movement / reservation |
| mysql | **`stock_movements`** | hot | 7,558 | ~+60 | insert only (append-only ledger) |
| mysql | `purchase_orders` | warm | 150 | ~+6 | insert, status updates, **hard delete** (discarded draft) |
| mysql | `purchase_order_lines` | warm | 495 | ~+15 | insert, update (received), cascade delete |
| mysql | **`shipments`** | hot | 3,067 | ~+90 | insert, status updates |
| mysql | **`shipment_events`** | hot | 24,203 | ~+270 | insert only |

Total at scale 1: **53,667 rows** (Postgres 16,284 · MySQL 37,383).

### The simulated history

`seed` simulates one year (`history_days: 365` before `reference_time`, default
`2026-12-01T00:00:00Z`): growing order volume, weekday pattern, Black Friday ×5 and a
December peak, evening hours. Each order's whole lifecycle is simulated — payment
attempts (6% fail; 65% retried), fulfilment split across warehouses of the customer's
country, carrier events, 3% cancellations, 4% post-delivery refunds (partial or full,
12% rejected) with stock returns — then **cut at `reference_time`**, so the database
looks like a snapshot of a live system: most orders delivered, some in flight.

### Invariants (checked by `stats --check`)

| Check | Rule |
|---|---|
| `skus_exist` | every SKU in `inventory`, `stock_movements`, `supplier_products`, `purchase_order_lines`, `shipments.items` exists in `sales.products` |
| `shipment_orders_exist` | every shipment's `(order_id, order_number)` is a Postgres order |
| `shipment_items_match` | shipment items are lines of that order; non-cancelled shipments ship each line's exact quantity |
| `inventory_matches_ledger` | `quantity_on_hand = SUM(stock_movements.quantity)` per (warehouse, sku), never negative |
| `reservations_match` | `quantity_reserved` = quantity in shipments still `created/picking/packed` |
| `order_totals` | each order has lines and `subtotal = SUM(line_total)` (plus DB CHECKs on line and grand totals) |
| `order_status_vs_shipments` | `pending/paid` → no shipment; `processing` → none shipped; `shipped` → some shipped; `delivered/refunded` → all delivered; `cancelled` → all cancelled |

They hold after the seed and after any workload run (verified by the tests). While the
workload is running, a check can catch a cross-database transaction between its MySQL
and Postgres commits (see [cross-database writes](#cross-database-writes)).

---

## Intentional data-quality issues

Silver curation is developed against these. They are deterministic, controlled by
`seed.messiness` (default `0.05`; `0` disables the rate-based ones) and never touch
business keys (SKU, order number, ids).

| # | Where | What | How often |
|---|---|---|---|
| 1 | `crm.customers.email` | case variants and stray whitespace: `Ana.Souza@Gmail.com ` | ~messiness |
| 2 | `crm.customers` | **near-duplicate customers**: same person registered twice, e-mail differing only in case/whitespace, tag `possible_duplicate` (the unique index is case-sensitive on purpose) | ~messiness × 0.2 |
| 3 | `crm.customers.first_name/last_name` | UPPER / lower / Title, trailing spaces | ~messiness |
| 4 | `crm.customers.phone` | heterogeneous formats from the locales (`+55 (011) 91234-5678`, `(555) 555-5555 x123`), 15% NULL | always |
| 5 | `crm.customers.tax_id` | CPF/CNPJ with or without punctuation; NULL for 15% BR and most US consumers | ~messiness × 2 |
| 6 | `crm.addresses.city` / `state_code` / `postal_code` | `São Paulo` vs `SAO PAULO` vs `sao paulo `; lowercase state; CEP with/without hyphen, ZIP+4 | ~messiness |
| 7 | `sales.products.name` / `brand` | trailing spaces, brand case variants (`NORDWIND`), 6% NULL brand, 20% NULL description | ~messiness |
| 8 | `sales.orders.coupon_code` | `save15 `, `Welcome10` vs `WELCOME10` | ~messiness × 3 of coupons |
| 9 | `sales.orders.ship_to_*` | snapshot of the (messy) address at order time — may differ from the current address | always |
| 10 | Soft deletes | `crm.customers.deleted_at` (~2%), `sales.products.deleted_at` + `is_active=false` (~3%), `suppliers.is_deleted/deleted_at` (~5%) — still referenced by history | always |
| 11 | `suppliers.name` / `contact_email` | trailing spaces, UPPER e-mails | ~messiness |
| 12 | `shipments.destination_city` | accent/case variants of the order city | ~messiness |
| 13 | `shipment_events.location` | free text in five styles: `São Paulo - SP`, `São Paulo/SP`, `SAO PAULO - SP`, `São Paulo, SP, BR` | ~messiness × 6 |
| 14 | `shipment_events` | **duplicate events** (carrier webhook retries: same shipment, type, `event_time`, place and text; new `event_id`; in the seed, payload `source=webhook-retry`) | ~messiness × 0.3 per shipment (seed), × 0.2 per event (workload) |
| 15 | Free text | `orders.notes`, `refunds.notes`, mixed pt/en, optional | 7% of orders |
| 16 | Time zones | Postgres `timestamptz` vs MySQL `DATETIME(6)` holding UTC without zone | always |
| 17 | Types | MySQL booleans are `TINYINT(1)`; JSON is `jsonb` vs `json`; money `numeric(12,2)` vs `DECIMAL(12,4)` costs | always |
| 18 | Split shipments | one order can have several shipments (one per warehouse); `shipments.order_number` is not unique | ~5% of orders |
| 19 | Late updates | orders/payments/refunds change status days after `created_at` → incremental loads must use `updated_at` | always |
| 20 | Ledger corrections | `stock_movements` of type `adjustment` (`Cycle count correction`) when a shipment found less stock than expected | ~1.5% of movements |

---

## Workload scenarios and mix

`oltp-sim simulate` runs one scenario per tick, chosen by weight (`workload.mix`; list with
`oltp-sim scenarios`). Each is one business transaction, guarded by `SELECT ... FOR UPDATE`
and a status check, so concurrent replicas or stale candidates are skipped, not corrupted.

| Scenario | Weight | Databases | CDC operations |
|---|---:|---|---|
| `new_order` | 24 | PG | c `orders`, `order_items`, `payments` (10%: also new `customers`/`addresses`) |
| `payment_progress` | 18 | PG | u `payments` (pending→authorized/captured/failed), c retry attempt, u `orders` (paid / cancelled) |
| `fulfil_order` | 10 | MySQL + PG | c `shipments`, `shipment_events`; u `inventory` (reserve); u `orders` → processing |
| `shipment_progress` | 20 | MySQL + PG | u `shipments`, c `shipment_events`; on ship c `stock_movements`, u `inventory`; u `orders` → shipped / delivered |
| `cancel_order` | 2 | PG + MySQL | u `orders`, `payments` (voided/refunded), c `refunds`; u `shipments`, `inventory` (release) |
| `edit_order` | 3 | PG | **d** `order_items` or u qty; u `orders` totals, u `payments` amount |
| `refund_request` | 2 | PG | c `refunds` |
| `refund_progress` | 2 | PG + MySQL | u `refunds`, `payments`, `orders` (refunded); c `stock_movements` (return) |
| `price_change` | 4 | PG | u + c `product_prices` (SCD2) |
| `catalog_update` | 1 | PG | u `products` (jsonb/array edits, soft delete) |
| `customer_signup` | 3 | PG | c `customers`, `addresses` |
| `customer_update` | 4 | PG | u `customers`; c / **d** `addresses` |
| `customer_delete` | 1 | PG | **d** `customers` + cascaded **d** `addresses` (customers without orders) |
| `stock_adjustment` | 3 | MySQL | c `stock_movements`, u `inventory` |
| `purchase_order` | 1.5 | MySQL | c `purchase_orders`, `purchase_order_lines` |
| `purchase_order_progress` | 1.5 | MySQL | u POs; **d** discarded drafts (+cascade lines); receive: c `stock_movements`, u `inventory`, lines |

Measured with the default mix (1,000 transactions): Postgres ≈ 1,200 inserts / 650 updates /
40 deletes, MySQL ≈ 550 inserts / 540 updates / 10–15 deletes. Unthrottled throughput on a laptop
is ~450–500 tx/s; the compose default is 5 tx/s (`OLTP_SIM_RATE`).

**Engine behaviour**

- *Rate*: ticks every `1/rate` s; if the databases are slower, it runs flat out without
  catch-up bursts. `rate: 0` = unthrottled. Achieved rate is in the stats.
- *Skips*: a scenario that does not apply (empty candidate pool, row changed state) is
  retried with another pick, up to 3 times per tick.
- *Determinism*: picks, values and candidate pools come from seeded RNGs and ordered queries;
  pools refresh every `pool_refresh_every` ticks (not by time). Same seed + same starting
  data ⇒ same operations (`--once N`). The RNG is salted with the starting max ids, so a
  second run on the same data does not regenerate the same UUIDs/codes.
- *Errors*: a failed transaction is rolled back and counted; lost connections reconnect;
  `max_consecutive_errors` failures in a row abort with exit 1.
- *Shutdown*: SIGINT/SIGTERM finish the current transaction, print the final stats, exit 0.
- *Stats*: a progress line on stderr every `stats_interval` s; at the end a JSON document
  (per scenario picked/ok/skipped/errors, per table insert/update/delete, p50/p95 latency).

### Cross-database writes

There is no distributed transaction (as in real life). Scenarios touching both databases
commit **MySQL first, then Postgres**. A crash in between leaves e.g. a shipment for an
order still `paid` in Postgres; `fulfil_order` checks for existing shipments, so it never
duplicates them. Documented because CDC consumers will see the two commits at different times.

---

## CLI reference

```
oltp-sim [--config FILE] [--log-level LEVEL] <command>

schema apply [--target all|postgres|mysql] [--no-create-database]
    Create databases (if missing), schemas, enums, tables, indexes, triggers; set REPLICA
    IDENTITY; create/refresh publication dbz_commerce; GRANT SELECT to existing CDC/reader roles.
    The publication also gets Debezium's tables when they exist (see "Debezium" below).
schema drop  [--target ...] [--database]       Drop all objects, or the whole databases.
seed [--scale X] [--seed N] [--reset | --if-empty] [--apply-schema] [--json]
    Refuses non-empty databases unless --reset (TRUNCATE ... RESTART IDENTITY) or --if-empty (skip).
simulate [--rate R] [--duration S] [--once N] [--seed N] [--mix a=w,b=w] [--stats-interval S] [--json]
stats [--check] [--json]                       Rows and max(updated_at) per table; --check: invariants (exit 1 if broken).
scenarios                                      List scenarios, weights, descriptions.
```

Exit codes: `0` ok · `1` runtime failure (database error, failed check, non-empty DB without
`--reset`) · `2` invalid usage or configuration. Logs go to stderr; with `--json` the last
stdout line is one JSON object.

## Configuration reference

File: `--config`, else `$OLTP_SIM_CONFIG` (the image sets `/app/config/simulator.yaml`), else
built-in defaults — identical to [`config/simulator.yaml`](config/simulator.yaml). Unknown keys
are errors. `${VAR}` / `${VAR:-default}` are expanded from the environment.

| Key | Default | Meaning |
|---|---|---|
| `postgres.host/port/database/user` | `${OLTP_PG_HOST:-localhost}` / `${OLTP_PG_PORT:-15432}` / `commerce` / `oltp` | connection |
| `postgres.password_env` | `OLTP_PG_PASSWORD` | **name** of the env var holding the password |
| `postgres.admin_database` | `postgres` | used to `CREATE DATABASE` |
| `postgres.cdc.publication` | `dbz_commerce` | publication for all 9 tables, plus Debezium's tables when they exist (`null` = none) |
| `postgres.cdc.replica_identity` | `full` | `full` (complete before-images, like MySQL FULL) or `default` (PK only) |
| `postgres.cdc.grant_select_to` | `[debezium, bronze_reader]` | roles granted USAGE+SELECT when they exist |
| `mysql.host/port/database/user` | `${OLTP_MYSQL_HOST:-127.0.0.1}` / `${OLTP_MYSQL_PORT:-13306}` / `operations` / `oltp` | connection |
| `mysql.password_env` | `OLTP_MYSQL_PASSWORD` | |
| `seed.seed` | `${OLTP_SEED:-42}` | dataset seed |
| `seed.scale` | `${OLTP_SEED_SCALE:-1}` | 0.01–1000; 1 ≈ 55k rows |
| `seed.locales` | `{pt_BR: 0.65, en_US: 0.35}` | customer mix (BR/BRL, US/USD) |
| `seed.reference_time` | `2026-12-01T00:00:00Z` | end of the history; `today` = UTC midnight (not deterministic across days) |
| `seed.history_days` | `365` | |
| `seed.messiness` | `0.05` | rate of the data-quality issues |
| `seed.batch_size` | `5000` | orders per load batch/commit |
| `seed.mysql_load_method` | `insert` (`load_data` in compose) | `load_data` falls back to `insert` if the server has `local_infile=OFF` |
| `workload.seed` | `${OLTP_SIM_SEED:-7}` | |
| `workload.rate` | `${OLTP_SIM_RATE:-5}` | tx/s, 0 = unthrottled |
| `workload.duration` | `${OLTP_SIM_DURATION:-0}` | seconds, 0 = until stopped |
| `workload.stats_interval` | `10` | |
| `workload.pool_refresh_every` / `pool_size` | `500` / `2000` | candidate pools |
| `workload.max_consecutive_errors` | `25` | |
| `workload.mix` | see table above | replaced wholesale when set |

---

## Connecting bronze extractors and Debezium

### Connection details (local compose)

| | PostgreSQL | MySQL |
|---|---|---|
| From the host | `localhost:15432`, db `commerce` | `127.0.0.1:13306`, db `operations` |
| From the compose network | `postgres:5432` | `mysql:3306` |
| Application user (owner) | `oltp` / `$OLTP_PG_PASSWORD` (superuser in compose) | `oltp` / `$OLTP_MYSQL_PASSWORD` (ALL on `operations`) |
| Read-only (bronze) | `bronze_reader` / `$OLTP_READER_PASSWORD` | `bronze_reader` / `$OLTP_READER_PASSWORD` |
| Names only (data portal) | `catalog_reader` / `$OLTP_CATALOG_READER_PASSWORD`: every table and column, no row | `catalog_reader` / `$OLTP_CATALOG_READER_PASSWORD`, the same |
| CDC | `debezium` / `$OLTP_DEBEZIUM_PASSWORD` (LOGIN REPLICATION + SELECT) | `debezium` (SELECT, RELOAD, SHOW DATABASES, LOCK TABLES, REPLICATION SLAVE/CLIENT) |

Other containers reach the databases through the host ports (or by joining the
`oltp-simulator_default` network).

### Bronze extractors (`processors/*/bronze`, `processors/BRONZE_JOB_SPEC.md`)

```yaml
version: 1
source:
  type: postgres                 # or mysql (port 13306, database operations, table shipments)
  host: localhost
  port: 15432
  database: commerce
  user: bronze_reader
  password_env: SOURCE_DB_PASSWORD
  table: sales.orders            # incremental: query: SELECT * FROM sales.orders WHERE updated_at >= '...'
target:
  path: s3://lake/bronze/commerce/sales/orders
```

Incremental extraction should use `updated_at` (indexed on every hot table). Postgres stamps
`statement_timestamp()`, MySQL `CURRENT_TIMESTAMP(6)`; both are commit-order-unsafe by a few
milliseconds under concurrency, so overlap the watermark a little (or use CDC).

### Debezium — already enabled

| PostgreSQL (`postgres:16`) | MySQL (`mysql:8.0`) |
|---|---|
| `wal_level=logical`, `max_wal_senders=10`, `max_replication_slots=10`, `max_slot_wal_keep_size=2GB` | `server-id=1`, `log-bin`, `binlog_format=ROW`, `binlog_row_image=FULL`, `gtid_mode=ON`, `enforce_gtid_consistency=ON`, `binlog_expire_logs_seconds=604800`, `default-time-zone=+00:00` |
| publication `dbz_commerce` (all 9 tables), `REPLICA IDENTITY FULL` on every table | `local_infile=1` (seed only) |

Debezium reads its own two tables through the publication as well: `public.debezium_signal`
(reloading a table) and `public.debezium_heartbeat` (keeps the slot advancing). The simulator
does not create them; in Kubernetes the bootstrap Job of the `oltp-simulator` chart does.
`schema apply` sets the publication's table list and includes each of the two that exists and
that its role owns:

- **Created before `apply`** (the order of the Kubernetes hooks): included.
- **Created after `apply`**: not published until `apply` runs again (`schema apply`, or
  `seed --apply-schema`, which the seed Job runs on every install and upgrade). Signal rows
  inserted before that are never delivered. A running connector needs no restart.
- **Owned by another role**: left out with a warning (PostgreSQL lets only the owner publish a
  table). Make the `apply` role their owner. An entry added by hand is removed by the next
  `apply`.

PostgreSQL connector (key settings):

```json
{
  "connector.class": "io.debezium.connector.postgresql.PostgresConnector",
  "database.hostname": "host.docker.internal", "database.port": "15432",
  "database.user": "debezium", "database.password": "${OLTP_DEBEZIUM_PASSWORD}",
  "database.dbname": "commerce", "topic.prefix": "commerce",
  "plugin.name": "pgoutput", "publication.name": "dbz_commerce", "publication.autocreate.mode": "disabled",
  "slot.name": "dbz_commerce", "table.include.list": "crm.*,sales.*",
  "decimal.handling.mode": "string", "time.precision.mode": "adaptive_time_microseconds"
}
```

MySQL connector (key settings):

```json
{
  "connector.class": "io.debezium.connector.mysql.MySqlConnector",
  "database.hostname": "host.docker.internal", "database.port": "13306",
  "database.user": "debezium", "database.password": "${OLTP_DEBEZIUM_PASSWORD}",
  "database.server.id": "184054", "topic.prefix": "operations",
  "database.include.list": "operations", "decimal.handling.mode": "string",
  "schema.history.internal.kafka.topic": "schema-history.operations"
}
```

Notes for CDC: enums arrive as strings, `jsonb`/`json` as JSON strings, `text[]` as arrays,
`TINYINT(1)` as boolean; deletes in `crm.customers` cascade to `crm.addresses` (one delete
event per address); `TRUNCATE` (only from `seed --reset`) emits truncate events in Postgres.
Drop a replication slot before `schema drop --database` (Postgres refuses to drop a database
with an active slot).

---

## Development and tests

Targets follow [`docs/component-contract.md`](../docs/component-contract.md):

| Command | What | Needs |
|---|---|---|
| `make lint` | `ruff format --check`, `ruff check`, `flake8` (complexity, via `uv tool run`), `mypy` | nothing external |
| `make test-unit` | **~3 s, no database**: config validation, DDL rendering, generator determinism and shapes, cross-db key consistency of generated data (the same invariant checks, in memory), messiness bounds, rate limiter, mix picker, pools, CLI | nothing external (no DB, no Docker, no network) |
| `make test-integration` | **~30 s** on live servers: schema apply/drop idempotency, seed determinism, `--reset/--if-empty`, cross-db consistency, `updated_at` triggers, LOAD DATA fallback, workload c/u/d mix, invariants after workload, workload determinism, rate limiting, SIGTERM shutdown | PostgreSQL 16 + MySQL 8.0 from `TEST_PG_*` / `TEST_MYSQL_*` (defaults `localhost:5432 test/test`, `127.0.0.1:3306 test/test`); creates and drops its own `oltp_it_*` databases, roles and replication slot (needs `wal_level=logical` and a superuser) |
| `make test-image` | the built image: applies the schema, seeds, runs a short workload and the cross-db checks | Docker, and the servers of `test-integration` |
| `make image` | `docker build` → `${IMAGE_REGISTRY}/oltp-simulator:${IMAGE_TAG}` (default `oltp-simulator:dev`); extra flags via `DOCKER_BUILD_ARGS` | Docker |
| `make clean` | remove caches and build outputs | |

Without make: `uv run pytest` runs the unit suite (the default `testpaths`), `uv run pytest tests/integration`
the integration suite.

---

## Deployment requirements

For the Helm charts (`k8s/`) and Terraform (`terraform/`, RDS) owners.

**Image**: `<registry>/oltp-simulator:<tag>` (build: `make image IMAGE_REGISTRY=... IMAGE_TAG=...`).
`ENTRYPOINT ["oltp-sim"]`, non-root uid `10001`, config baked at `/app/config/simulator.yaml`
(`OLTP_SIM_CONFIG`), no ports exposed, no volume needed, no S3 access.

**Two workloads**

| | Seed | Workload |
|---|---|---|
| Kind | one-off **Job** (Helm hook / init) | long-running **Deployment** (1 replica; more replicas with different `OLTP_SIM_SEED` are safe) |
| Args | `seed --apply-schema --if-empty` (idempotent, safe to re-run) | `simulate` |
| CPU / memory | request 500m / 512Mi, limit 1 CPU / 1Gi (scale 10: ~8 s to generate, ~125 MB peak) | request 100m / 128Mi, limit 500m / 256Mi at ≤ 50 tx/s |
| Termination | — | SIGTERM → graceful within ~1 s; `terminationGracePeriodSeconds: 20` |
| Health | exit code | process liveness (exit 1 after `max_consecutive_errors`); progress line every 10 s |

**Environment variables**

| Variable | Secret | Example |
|---|---|---|
| `OLTP_PG_HOST`, `OLTP_PG_PORT`, `OLTP_PG_DATABASE`, `OLTP_PG_USER` | no | `commerce.xxxx.rds.amazonaws.com`, `5432`, `commerce`, `oltp` |
| `OLTP_PG_PASSWORD` | **yes** | |
| `OLTP_MYSQL_HOST`, `OLTP_MYSQL_PORT`, `OLTP_MYSQL_DATABASE`, `OLTP_MYSQL_USER` | no | `operations.xxxx.rds.amazonaws.com`, `3306`, `operations`, `oltp` |
| `OLTP_MYSQL_PASSWORD` | **yes** | |
| `OLTP_SEED_SCALE`, `OLTP_SEED`, `OLTP_SEED_REFERENCE_TIME`, `OLTP_SEED_MYSQL_LOAD_METHOD` | no | `1`, `42`, `2026-12-01T00:00:00Z`, `insert` |
| `OLTP_SIM_RATE`, `OLTP_SIM_SEED`, `OLTP_SIM_DURATION` | no | `5`, `7`, `0` |
| `OLTP_SIM_CONFIG` | no | mount a ConfigMap to change the mix / CDC settings |

**Database parameters** (RDS parameter groups)

| PostgreSQL 16 | MySQL 8.0 |
|---|---|
| `rds.logical_replication = 1` (sets `wal_level=logical`) | `binlog_format = ROW` |
| `max_replication_slots ≥ 10`, `max_wal_senders ≥ 10` | `binlog_row_image = FULL` |
| `max_slot_wal_keep_size = 2048` (MB) | `gtid-mode = ON`, `enforce_gtid_consistency = ON` |
| `timezone = UTC` (recommended) | `time_zone = UTC` (recommended), binlog retention: `CALL mysql.rds_set_configuration('binlog retention hours', 168)` |
| | `server-id`: set by RDS (unique); automated backups must be ON for binlogs |
| | `local_infile = 1` only if `OLTP_SEED_MYSQL_LOAD_METHOD=load_data` (default `insert` needs nothing) |

**Database users and privileges**

| User | PostgreSQL | MySQL |
|---|---|---|
| `oltp` (simulator) | owner of database `commerce` (CREATE on it), or `rds_superuser`; creates schemas `crm`/`sales`, the function `public.oltp_set_updated_at`, the publication (table owner may create `FOR TABLE`) | `ALL` on `operations.*` (CREATE DATABASE only if the DB does not exist) |
| `debezium` | `LOGIN REPLICATION` (`rds_replication` on RDS) + `CONNECT`; `USAGE`/`SELECT` granted by `schema apply` | `SELECT, RELOAD, SHOW DATABASES, LOCK TABLES, REPLICATION SLAVE, REPLICATION CLIENT ON *.*` |
| `bronze_reader` | `CONNECT`; `USAGE`/`SELECT` granted by `schema apply` | `SELECT, SHOW VIEW ON operations.*` |
| `catalog_reader` | `CONNECT` only: `pg_catalog` shows every user the names of tables and columns. Never in `grant_select_to` | `REFERENCES ON operations.*`: shows the columns in `information_schema`; `SELECT` is refused |

The simulator creates no users: in compose the init scripts in `docker/*/initdb/` do; in the
cloud, Terraform should. Role names in `postgres.cdc.grant_select_to` are granted only if they exist.

**Network**: egress to both databases only (5432 / 3306). Sizing: scale 1 ≈ 20 MB per DB,
scale 10 ≈ 200 MB; the workload at 5 tx/s adds ≈ 20 MB/day per DB plus WAL/binlog.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `seed`: *the databases are not empty* | `seed --reset` (truncates) or `--if-empty` (skip) |
| `password_env names OLTP_PG_PASSWORD, but that environment variable is not set` | export the password variables (compose reads them from `.env`) |
| `docker compose` fails with *copy .env.example to .env* | `cp .env.example .env` |
| Image build fails with `CERTIFICATE_VERIFY_FAILED` behind a TLS-intercepting proxy | `make image DOCKER_BUILD_ARGS="--secret id=extra_ca,src=/path/to/proxy-ca.crt"` (in this dev sandbox: `/root/.ccr/ca-bundle.crt`); add `--build-arg HTTPS_PROXY=...` if PyPI is only reachable through a proxy |
| Port 15432/13306 already used | `OLTP_PG_HOST_PORT=25432 OLTP_MYSQL_HOST_PORT=23306` in `.env` |
| `schema drop --database` hangs/fails on Postgres | an active Debezium replication slot: `SELECT pg_drop_replication_slot('dbz_commerce')` first |
| Changed passwords in `.env` but login fails | the init scripts run only on an empty volume: `docker compose down -v` |
| `LOAD DATA` warning *local_infile=OFF; falling back* | harmless; set the server's `local_infile=1` to use LOAD DATA |
| Workload `skipped` count grows | normal when pools drain (e.g. no paid orders yet); pools refresh every `pool_refresh_every` ticks |
| Different data with the same seed on another machine | the Faker version changed: install from `uv.lock` (`uv sync --frozen`) |
