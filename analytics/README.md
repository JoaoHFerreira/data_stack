# analytics/: what the tables mean

One file per silver and gold table of the batch pipeline says which columns it has, what they mean and who owns it. It is for people
who want to know what they can ask, and for tools that need the list of columns before they can read
the Parquet files. The [data portal](../portal/README.md) shows them.

```
analytics/tables/gold/commerce/daily_sales.yaml     the definition
      s3://lake/gold/commerce/daily_sales/          the files, at the same path
                 gold_commerce.daily_sales          the name in SQL: <layer>_<domain>.<table>
```

Gold:

| Table | One row per |
|---|---|
| [daily_sales](tables/gold/commerce/daily_sales.yaml) | UTC day, currency, channel, country |
| [product_sales](tables/gold/commerce/product_sales.yaml) | UTC day, currency, product |
| [delivery_performance](tables/gold/commerce/delivery_performance.yaml) | UTC month, warehouse, carrier |

Silver: [tables/silver/commerce/](tables/silver/commerce/), one file per table of the pipeline
`commerce__lake_daily`. The tables that CDC keeps up to date have no definition yet.

The descriptions are one line each. The rules behind the numbers are in
[docs/business-rules.md](../docs/business-rules.md), which wins if the two ever differ.

## Format

```yaml
description: Orders, refunds and money of each UTC day.
owner: data-team              # who answers questions about the table
keys: [day, currency]         # one row per combination, never empty
columns:                      # all of them, in the order of the file
  - name: day
    type: date
    description: UTC day the order was placed or the refund was paid out
  - name: customer_id
    type: bigint
    description: Who ordered
    personal: true            # about a person: hidden until somebody may see it (silver only)
```

`personal` is a mark, not a protection: it hides nothing in the lake. Gold has no personal columns.

The types are those a [gold job](../processors/GOLD_JOB_SPEC.md#query) can write, in lower case:
`varchar`, `integer`, `bigint`, `double`, `decimal(p,s)`, `boolean`, `date`, `timestamp` (UTC). They
name no query engine: what an engine calls them is the concern of whatever sends the definitions
to it. Silver keeps small and unsigned integers of the source, and its engines store them in different
widths: there the definition names the type that holds every value.

## What keeps them true

| Check | When | Catches |
|---|---|---|
| [test_table_definitions.py](../processors/duckdb/gold/tests/unit/test_table_definitions.py) runs the pipeline's jobs on a few rows and compares names, order, types and keys with the Parquet files they write | every pull request that touches a definition, a query or the gold processor | a changed query or definition, a measure that the business rules do not explain, a table without a definition |
| the [portal](../portal/server/tests/test_repository.py) reads them together with the pipelines | every pull request that touches a definition or a pipeline | a silver or gold table without a definition, a definition without a table, other keys than the job, a column that sounds personal without the mark |
| the [end-to-end test](../e2e/README.md#what-it-checks) compares the silver and gold files in the lake | a pull request that affects the pipeline | a type that comes from the real source tables |
