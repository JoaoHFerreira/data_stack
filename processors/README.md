# processors/: batch bronze, silver and gold jobs

Containers that move data through the lake, started by Airflow with one job file. Bronze and
silver have three engines that accept the same job; gold has one:

| Layer | What it does | Contract | DuckDB | Spark | Rust |
|---|---|---|---|---|---|
| bronze | database table or query to Parquet | [BRONZE_JOB_SPEC.md](BRONZE_JOB_SPEC.md) | [bronze](duckdb/bronze/README.md) | [bronze](spark/bronze/README.md) | [bronze](rust/bronze/README.md) |
| silver | bronze Parquet to curated Parquet | [SILVER_JOB_SPEC.md](SILVER_JOB_SPEC.md) | [silver](duckdb/silver/README.md) | [silver](spark/silver/README.md) | [silver](rust/silver/README.md) |
| gold | several silver tables to one small aggregate | [GOLD_JOB_SPEC.md](GOLD_JOB_SPEC.md) | [gold](duckdb/gold/README.md) | | |

[silver_conformance](silver_conformance/README.md) runs the same silver jobs on the three
engines and compares the results. There is no such suite for bronze.

**When to use.** For scheduled batch loads. Tables that change all day or need deletes
propagated use [CDC](../cdc/README.md) instead. Which engine:
[Choosing an engine](../README.md#choosing-an-engine).

## What is in each layer

Every table of the two source databases, and where it is today. Batch is the DAG
[commerce__lake_daily](../airflow/dags/domains/commerce/lake_daily.yaml), every night, to
`<layer>/commerce/<table>` (Parquet). CDC is optional, runs continuously and writes Delta tables; gold
never reads them.

| Source table | bronze | silver, batch | silver, CDC | Gold tables that read it |
|---|---|---|---|---|
| `sales.orders` | Spark, without unused personal data | Spark | `silver/sales/orders` | `daily_sales`, `product_sales` |
| `sales.order_items` | Rust | Rust | `silver/sales/order_items` | `daily_sales`, `product_sales` |
| `sales.refunds` | DuckDB, without `notes` | DuckDB | | `daily_sales` |
| `sales.products` | DuckDB | DuckDB | | `product_sales` |
| `sales.categories` | DuckDB | DuckDB | | `product_sales` |
| `operations.shipments` | Rust, without personal data | Rust | `silver/operations/shipments` | `delivery_performance` |
| `operations.warehouses` | DuckDB | DuckDB | | `delivery_performance` |
| `operations.shipment_events` | Rust, without personal data | Rust | `silver/operations/shipment_events` | |
| `sales.payments` | | | `silver/sales/payments` | |
| `crm.customers` | | | `silver/sales/customers` | |
| `operations.inventory` | | | `silver/operations/inventory` | |
| `operations.stock_movements` | | | `silver/operations/stock_movements` | |
| the other tables of [the simulator](../oltp_simulator/README.md): addresses, prices, suppliers, purchase orders | | | | |

- The bronze jobs of `orders`, `refunds`, `shipments` and `shipment_events` list their columns. So the address, notes and
  metadata of an order, the notes of a refund, the recipient, address, tracking code and contents of a shipment, and the
  place, text and raw message of a delivery event never reach the lake through them. The connectors of CDC leave out the
  same columns, and those of customers and payments that nothing uses (`config.column.exclude.list` in [the instances](../cdc/connectors/instances)).
- Gold: [daily_sales, product_sales and delivery_performance](../docs/business-rules.md), built by
  `duckdb-gold` into `gold/commerce/<table>`.
- `delivery_performance` reads `shipments` and not `shipment_events`: an event that arrives twice
  cannot change it.
- A carrier can send the same event twice, and the source stores both. Batch silver keeps the first one of
  each `shipment_id`, `event_type` and `event_time`. The CDC table of `shipment_events` mirrors the
  source, repeats included: count events in the batch table, or remove the repeats in the query.

## Run

From the repository root; names are those of `make components`:

```bash
make lint test-unit COMPONENTS="duckdb-bronze duckdb-silver"
make test-integration COMPONENTS=duckdb-silver     # needs local services
make -C processors/duckdb/silver image             # one image
```

Every image takes `--job FILE` or `--job-json '...'`. Job examples are in the specs and in each
engine's README; pipelines that use them are in
[airflow/dags/domains/commerce](../airflow/dags/domains/commerce).
