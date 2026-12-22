# analytics/: what the tables mean

One file per silver and gold table of the batch pipeline says which columns it has, what they mean and
who owns it. It is for people who want to know what they can ask, and for tools: the
[data portal](../portal/README.md) shows the definitions, and Trino needs the list of columns before it
can read the Parquet files of gold. The dashboards on gold are here too, and the jobs that bring the
tables to Trino and the dashboards to Metabase.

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

## Dashboards

A file in [dashboards/](dashboards/) is one Metabase dashboard: a filter, and cards with their SQL, place and look.
There is one, [Sales and deliveries](dashboards/commerce/sales_and_deliveries.yaml), on the three gold tables. The metabase
chart publishes the files with [jobs/publish_dashboards.py](jobs/publish_dashboards.py) after every install and upgrade
([how to switch it on and log in](../k8s/charts/metabase/README.md#dashboards-on-gold)).

The job creates the administrator at the first start, then the connection to Trino, then the cards and the dashboard. Running
it again is safe:

| Situation | What the job does |
|---|---|
| the card or dashboard exists | it is found by its name and changed in place, so links keep working |
| somebody changed it in Metabase | Git wins |
| it is no longer in Git | it goes to Metabase's trash, where it can be restored |
| somebody saved a card of their own | nothing, as long as it is not in the collection *From Git* |
| a card gives an error | the card is named under `failing`; this is not a failure, for the same reason as `unreadable` above |
| Trino does not answer, or the password is wrong | the job fails and says so |

`sql` may use only what Trino and Athena share, so that the same file can serve AWS later. Money is always
filtered by one currency, because amounts of two currencies cannot be added up. `settings` are Metabase's own
`visualization_settings`.

### Which dashboards use a table

A program answers this from the files, without Metabase. Metabase is only needed for the link.

```yaml
name: Sales and deliveries                  # the title; unique, also among the cards
cards:
  - name: Net sales
    sql: |
      SELECT sum(net_amount) AS net_sales
      FROM gold_commerce.daily_sales
```

- **The tables of a card** are the names after `FROM` and `JOIN` in its `sql`, always as `<layer>_<domain>.<table>`. That is
  the definition `tables/<layer>/<domain>/<table>.yaml`. A unit test checks that every name there has one.
- **The link** is `<Metabase>/dashboard/<id>`, and `?currency=USD` also chooses the filter (`filter.variable`). Metabase gives
  the `id` when it creates the dashboard. It stays the same at every publishing, but another Metabase, or one with an
  empty application database, has another. So look it up by name, never write it down:
  `GET /api/search?models=dashboard&q=<name>`, then the item of `data` with exactly this `name`, and `From Git` as `collection.name`.
- **The rights.** An API key (header `x-api-key`) of a group that may only read the collection is enough. A new Metabase
  lets the group *All Users* change everything: set its collections to *View* first, or a key in any group can write.

## Run it

```bash
make -C analytics lint test-unit       # no Docker
make -C analytics test-integration     # Trino and Metabase in Docker, as in their charts; about 3 GB of memory
```

| Variable | Default | Meaning |
|---|---|---|
| `TEST_S3_ENDPOINT` | none | an S3 for the tests, with `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; without it a moto server is started |
| `ANALYTICS_TRINO_PORT`, `ANALYTICS_METABASE_PORT`, `ANALYTICS_MOTO_PORT` | 18085, 18086, 9121 | ports of the test's containers and moto |

`register_tables.py` needs `TRINO_URL` and `LAKE_GOLD_URI`. `publish_dashboards.py` needs `METABASE_URL`,
`METABASE_ADMIN_EMAIL`, `METABASE_ADMIN_PASSWORD`, `TRINO_HOST` and `TRINO_PORT`.

## What keeps them true

| Check | When | Catches |
|---|---|---|
| [test_table_definitions.py](../processors/duckdb/gold/tests/unit/test_table_definitions.py) runs the pipeline's jobs on a few rows and compares names, order, types and keys with the Parquet files they write | every pull request that touches a definition, a query or the gold processor | a changed query or definition, a measure that the business rules do not explain, a table without a definition |
| the [portal](../portal/server/tests/test_repository.py) reads them together with the pipelines | every pull request that touches a definition or a pipeline | a silver or gold table without a definition, a definition without a table, other keys than the job, a column that sounds personal without the mark |
| the [end-to-end test](../e2e/README.md#what-it-checks) compares the silver and gold files in the lake, asks Trino for every row of gold, and the dashboard for its totals | a pull request that affects the pipeline | a type that comes from the real source tables, or a gold table that Trino or Metabase cannot read |

## Deployment requirements

No image: the charts run the files of `jobs/` in a plain Python image. The registration may create and drop tables in Trino
as the user `catalog-register`, and needs no access to the lake. The publishing needs the password of Metabase's
administrator, from a Secret. Both run only on kind.
