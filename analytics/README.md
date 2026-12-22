# analytics/: what the tables mean

One file per silver and gold table of the batch pipeline says which columns it has, what they mean and
who owns it. It is for people who want to know what they can ask, and for tools: the
[data portal](../portal/README.md) shows the definitions, and Trino needs the list of columns before it
can read the Parquet files of gold. The job that gives them to Trino is here too.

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

## Registration in Trino

[jobs/register_tables.py](jobs/register_tables.py) makes the tables of Trino equal to the
definitions of the gold layer; those of other layers are not registered. The
[trino chart](../k8s/charts/trino/README.md) runs it after every install and upgrade. In Trino a table is only a list of
columns and a folder, so the job never touches a file of the lake, and running it again is safe:

| In Git | In Trino | What people see |
|---|---|---|
| nothing changed | nothing is done | the same |
| a new table | it is created, with the descriptions | an empty table until the gold job has run |
| a new column | the table is replaced | the column is empty until the gold job has run again |
| a changed type | the table is replaced, and the job names the table under `unreadable` | that column fails with a clear message until the gold job has run again; the others work. A few types can be read as another one, for example an integer as text |
| a renamed column | the table is replaced | the same as a new column; the old name fails |
| a removed table | the table is dropped | the name is gone; the files stay in the lake |

An unreadable column is not a failure, because it is expected between a deployment and the next run. A wrong
definition is: the job stops before it changes anything. So does an empty list, which would otherwise drop every table.

## Run it

```bash
make -C analytics lint test-unit       # no Docker
make -C analytics test-integration     # Trino in Docker with the chart's configuration, about 1.5 GB of memory
```

| Variable | Default | Meaning |
|---|---|---|
| `TEST_S3_ENDPOINT` | none | an S3 for the tests, with `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; without it a moto server is started |
| `ANALYTICS_TRINO_PORT`, `ANALYTICS_MOTO_PORT` | 18085, 9121 | ports of the test's Trino and moto |

The job itself needs `TRINO_URL` and `LAKE_GOLD_URI` (one `LAKE_<LAYER>_URI` for each layer that has definitions).

## What keeps them true

| Check | When | Catches |
|---|---|---|
| [test_table_definitions.py](../processors/duckdb/gold/tests/unit/test_table_definitions.py) runs the pipeline's jobs on a few rows and compares names, order, types and keys with the Parquet files they write | every pull request that touches a definition, a query or the gold processor | a changed query or definition, a measure that the business rules do not explain, a table without a definition |
| the [portal](../portal/server/tests/test_repository.py) reads them together with the pipelines | every pull request that touches a definition or a pipeline | a silver or gold table without a definition, a definition without a table, other keys than the job, a column that sounds personal without the mark |
| the [end-to-end test](../e2e/README.md#what-it-checks) compares the silver and gold files in the lake, and asks Trino for every row | a pull request that affects the pipeline | a type that comes from the real source tables, or a table that Trino cannot read (gold) |

## Deployment requirements

No image: the chart runs the job's file in a plain Python image. The job may create and drop tables in Trino as the user
`catalog-register`, and needs no access to the lake. It runs only on kind.
