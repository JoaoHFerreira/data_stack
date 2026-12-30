# analytics/: what the tables mean

One file per silver and gold table says which columns it has, what they mean and
who owns it. It is for people who want to know what they can ask, and for tools: the
[data portal](../portal/README.md) shows the definitions, and Trino needs the list of columns before it
can read the Parquet files of gold. The dashboards on gold are here too, and three jobs: one brings the tables to
Trino, one the dashboards to Metabase, and one reports the columns of the lake that
[nobody described](#columns-that-nobody-described). A number that several people use, such as the share on time, is
defined once, in [metrics/](#metrics-one-definition-for-each-number).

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

Silver, one file per table:

| Folder | Written by |
|---|---|
| [tables/silver/commerce/](tables/silver/commerce/) | the pipeline `commerce__lake_daily`, each night |
| [tables/silver/sales/](tables/silver/sales/), [tables/silver/operations/](tables/silver/operations/) | [CDC](../cdc/README.md), within seconds of a change in the source: the **live** tables |

Some tables of a source are in both. The two descriptions then say which one to use: the nightly one for reports, the
live one for the state of this minute.

The descriptions are one line each. The rules behind the numbers are in
[docs/business-rules.md](../docs/business-rules.md), which wins if the two ever differ.

## Check the files

After a change in `tables/`, this finds the mistakes in the form of the files, in seconds and without Docker:

```bash
make -C analytics check-tables
```

One line per mistake, all of them at once. It ends with an error when there is one:

```
silver/commerce/orders.yaml: owner "dta-team" is not known, did you mean data-team?
silver/commerce/orders.yaml: column order_number: type "strng" is not known, did you mean varchar?
```

| It finds | |
|---|---|
| a file | that is not valid YAML, or does not end in `.yaml` |
| a place | that is not `silver/<domain>/<table>.yaml` or `gold/<domain>/<table>.yaml`, or a comment at the top that names another table |
| keys | unknown or missing, also in a column; `personal` or `live` in gold; a live table without `live: true`, seen from its column `_cdc_op` |
| values | no description, an unknown type or owner, a column twice, a name that SQL cannot take |
| `keys` | a key column that does not exist or is named twice |

**The owners it knows** are the `default_args.owner` of the pipelines in
[airflow/dags/domains](../airflow/dags/domains): there is no other list of teams. So a new owner is first the owner of a
pipeline, and a typo there is accepted here.

It does not know whether a meaning or a number is right, or whether a pipeline writes the table: the
[table below](#what-keeps-them-true) says what does. For programs,
`make -s -C analytics check-tables ARGS=--json` writes one line of JSON:
`{"version": 1, "files": 11, "mistakes": [{"file": "...", "column": null, "message": "..."}]}`.

## Format

```yaml
description: Orders, refunds and money of each UTC day.
owner: data-team              # who answers questions about the table
live: true                    # only for a table that CDC keeps up to date (silver only)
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

`personal` is a mark, not a protection: it hides nothing in the lake. It does close the table for
[SQL](#registration-in-trino). Gold has no personal columns.

`live` says that the files are Delta, not Parquet. Read as Parquet, the folder also gives old versions of a row and rows
that the source deleted, without an error. So such a table is closed for SQL and for new gold tables, also when it has no
personal column. It has the columns that [CDC adds](../cdc/CDC_SPEC.md), and one with `_deleted` keeps the rows that the
source deleted.

The types are those a [gold job](../processors/GOLD_JOB_SPEC.md#query) can write, in lower case:
`varchar`, `integer`, `bigint`, `double`, `decimal(p,s)`, `boolean`, `date`, `timestamp` (UTC), and
`array(varchar)` for a list of texts. They
name no query engine: what an engine calls them is the concern of whatever sends the definitions
to it. The list is in [jobs/register_tables.py](jobs/register_tables.py) (`TYPE_NAMES` and `TYPE`), which the check
above uses too. Silver keeps small and unsigned integers of the source, and its engines store them in different
widths: there the definition names the type that holds every value.

## Metrics: one definition for each number

A metric is a number on top of a gold table that everybody should calculate in the same way. One file in
[metrics/](metrics/) defines it. This is the [semantic layer](../docs/detailed-todo/numbers-access-api.md#1-semantic-layer):
**the files are checked, and [dashboards](#a-number-by-its-name) take a number by its name, and the [portal](../portal/README.md) shows what it means and answers with it.**

```yaml
# analytics/metrics/<domain>/<name>.yaml; the file name is the name of the metric
title: Share on time
description: Of the delivered shipments with an estimated day, the share that arrived on or before it.
owner: data-team
table: gold/commerce/delivery_performance     # one gold table, by the path of its definition
formula: CAST(sum(on_time) AS double) / nullif(sum(on_time) + sum(late), 0)
unit: share                                   # share, count or amount
split_by: [month, carrier]                    # the columns by which it may be split; with money always currency
rule: docs/business-rules.md#delivery_performance-one-row-per-month-warehouse-and-carrier
```

`make -C analytics check-metrics` finds mistakes in the same way as `check-tables`: one line each, in seconds, or JSON with
`ARGS=--json`. Besides names, owners and links it refuses formulas that give a wrong number **without an error**:

| Refused | Because |
|---|---|
| `avg(...)`, or `sum()` of a `double` such as `days_to_deliver_avg` | an average of averages is wrong |
| a column outside `sum()` | the result would depend on how the number is split |
| a division of whole numbers without `CAST(... AS double)` | 3 / 4 is 0 in SQL |
| a name that is also a column of its table | nobody could tell the two apart |
| a fixed number, except the 0 of `nullif`; a `sum()` inside a `sum()` | `sum(orders) + 1` adds one for each group |
| a `CAST` to anything but `double`, a `nullif` with another value than 0, a table name before a column | each hides a wrong number, or reads another table |
| a division without `nullif(..., 0)` | a month without deliveries would give an error in place of an empty number |
| money without `currency` in `split_by`, whatever `unit` says; an `amount` on a table without `currency` in its keys | two currencies are never added up |
| a split by a measure (`double`, `decimal`, or a column of the formula) or by a column that starts with `_` | it gives one group per value |

**For money, `currency` in `split_by` is a duty, not a choice:** every answer is for one currency, by a split or by a filter. There is
no total over all currencies.

Limits: a `decimal` column of a table with a currency is taken for money, and a `double` never is a total. Both are true for
the gold tables of today. A whole number that is a measure but not in the formula, such as `shipments`, is accepted as a split.

Applications get these numbers from an [API](../api/README.md), which is one file in [apis/](apis/).

A metric never decides what a number means. That is in [business-rules.md](../docs/business-rules.md), and `rule` links to the
heading there. A new metric, or another meaning of one, needs the owner.

## Registration in Trino

[jobs/register_tables.py](jobs/register_tables.py) makes the tables of Trino equal to the
definitions of gold, and of silver without a personal column. A live table is never among them. The
[trino chart](../k8s/charts/trino/README.md) runs it after every install and upgrade. In Trino a table is only a list of
columns and a folder, so the job never touches a file of the lake, and running it again is safe:

| In Git | In Trino | What people see |
|---|---|---|
| nothing changed | nothing is done | the same |
| a new table | it is created, with the descriptions | an empty table until the gold job has run |
| a new column | the table is replaced | the column is empty until the gold job has run again |
| a changed type | the table is replaced, and the job names the table under `unreadable` | that column fails with a clear message until the gold job has run again; the others work. A few types can be read as another one, for example an integer as text |
| a renamed column | the table is replaced | the same as a new column; the old name fails |
| a silver column is now `personal` | the table is dropped | the name is gone; the files stay in the lake |
| a removed table | the table is dropped | the name is gone; the files stay in the lake |

An unreadable column is not a failure, because it is expected between a deployment and the next run. A wrong
definition is: the job stops before it changes anything. So does an empty list, which would otherwise drop every table.

## Columns that nobody described

A source can get a new column at any time. A bronze job that reads a whole table takes it along, silver keeps it, and
CDC adds it by itself. [jobs/check_columns.py](jobs/check_columns.py) makes that visible. It compares names, and reads no row:

| Table | Which columns it has | Compared with |
|---|---|---|
| silver, batch | the run record of the job ([silver spec](../processors/SILVER_JOB_SPEC.md#run-log)) | its definition |
| bronze, batch | the run record of the job ([bronze spec](../processors/BRONZE_JOB_SPEC.md#run-log)) | the definition of the silver table made from it, because bronze has none |
| kept by CDC | the schema in the log of the Delta table, as it is now | its definition |

Gold is not checked: its jobs name every column, and a test compares them with the definitions.

The task `check_columns` runs it every night after the silver jobs of `commerce__lake_daily`. By hand, for the newest
run of each table, with the S3 settings of [airflow/README.md](../airflow/README.md#rejected-rows):

```bash
cd analytics
uv run python jobs/check_columns.py tables --domain commerce --lake s3://lake > /tmp/report.json
```

What it says, and what to do:

| Line | Meaning | What to do |
|---|---|---|
| `new column x (string) is not described` | the source has a column that no definition has | describe it here, with `personal: true` if it is about a person; or leave it out of the job (`source.query` in bronze keeps it out of the lake, `exclude` in silver only out of silver) |
| `and its name sounds personal` | one of the words in `PERSONAL_WORDS` is in the name. A hint: `sku_7` could hold an e-mail address too | look at this one first |
| `column x is described, but was not written` | removed in the source. Together with a new column: renamed | change the definition |
| `nobody described this table` | said once, with the columns that sound personal, not once per column | write a definition |
| `unknown` | no record of a good run: the job failed, or its image lists no columns. **It does not mean that nothing is new** | look at the job |

A new column shows in bronze and in silver, because it is in both. A bronze column that the silver job names in
`exclude` is not new: somebody decided about it. It is in the report under `left_out`.

**A report, not a stop.** The owner has not decided whether a new column should stop the pipeline, so exit code 0 also
means "found something". With `--stop` the exit code is 3 for a new column or an unknown table, not for a table without
definition or a column that is gone. To use it in the pipeline, add `--stop` to the task, remove its `trigger_rule`, and
add it to the `upstream` of the gold tasks: silver is written by then, gold is not.

### The report

With `--save`, `s3://<lake>/quality/columns/<domain>/<run>.json`, one file per DAG run. A repeated run replaces its own.
The names sort by time, so the last one is the newest.

```json
{"version": 1, "domain": "commerce", "run": "20261221T021700", "checked_at": "2026-12-21T02:24:10Z",
 "summary": {"described": 15, "differs": 1, "not_described": 0, "unknown": 0, "new_columns": 1, "missing_columns": 0},
 "tables": [
   {"table": "silver.commerce.products", "kind": "batch", "status": "differs", "reason": null,
    "run_id": "<uuid>", "written_at": "2026-12-21T02:19:02.120000Z", "columns": 17,
    "new": [{"name": "supplier_email", "type": "string"}],
    "missing": [], "left_out": [], "sounds_personal": ["supplier_email"]}]}
```

| Key | Meaning |
|---|---|
| `version` | changes when a key changes its meaning or goes away; new keys can appear without it |
| `run` | the DAG run (`ts_nodash`, UTC) |
| `summary` | how many tables have each status, and how many columns are new or missing. A column new in bronze and silver counts twice |
| `table` | `<layer>.<domain>.<table>`; with `/` for `.` and `.yaml` it is the path of the definition |
| `kind` | `batch` or `cdc` |
| `status` | `described`: nothing to do. `differs`: see `new` and `missing`. `not_described`, `unknown`: see `reason` |
| `run_id`, `written_at` | the run of the job that wrote the columns; null for CDC and for `unknown` |
| `columns` | how many the table has; null for `unknown` |
| `new` | written and not described, with the [type name of the job specs](../processors/BRONZE_JOB_SPEC.md) |
| `missing` | described and not written; silver and CDC only |
| `left_out` | bronze only: named in `exclude` of the silver job |
| `sounds_personal` | names among `new`, or among all columns of a table that is `not_described` |

It says what the source had at that run, with names of columns and never a value.

**Limits.** It reads the tables of one domain and one DAG run: with a second batch pipeline in the domain, the tables
of the other one are `unknown`. A table that left the pipeline stays `unknown` until its folder in `_runs/` is deleted.
A type that changed is not reported here.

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

### A number by its name

A card takes a [metric](#metrics-one-definition-for-each-number) by its name, and holds no copy of the formula:

```sql
SELECT carrier, metric(on_time_share) AS on_time_share
FROM gold_commerce.delivery_performance
GROUP BY 1
```

The job puts the formula in its place, in brackets, before it sends the card. So Metabase shows plain SQL, and a changed file
reaches every card at the next deployment. The card is one plain `SELECT` from the table of the metric, named once: no second table, alias, subquery
or comment, because a table read twice doubles a total. A name that does not exist, or another source, is a line in `check-metrics` and stops the publishing before anything is changed.

`check-metrics` also looks at how the card splits the number:

- Every column beside the metric, also in a filter or an order, must be in its `split_by`.
- A card with money filters with `currency = ` one value, joined only by `AND`, or groups by `currency` and shows it.
- Only `+`, `-`, `*` and `/` may be used on a metric. A function around it, or `OVER`, can add up what the card has split.
- What it cannot follow, such as `ROLLUP`, `*` or the optional `[[ ]]` of Metabase, is refused.

This needs an SQL parser, which the publishing job does not have. So the job does not repeat it: CI refuses such a card before it is merged.

`metric(...)` is not a function of Trino: to try the SQL of a card by hand, copy it from Metabase.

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
- **The columns of a card** need the SQL to be understood: [stack-lineage](../lineage/README.md#what-uses-a-column) does
  that, and says which cards use a column, also one of a source database.
- **The link** is `<Metabase>/dashboard/<id>`, and `?currency=USD` also chooses the filter (`filter.variable`). Metabase gives
  the `id` when it creates the dashboard. It stays the same at every publishing, but another Metabase, or one with an
  empty application database, has another. So look it up by name, never write it down:
  `GET /api/search?models=dashboard&q=<name>`, then the item of `data` with exactly this `name`, and `From Git` as `collection.name`.
- **The rights.** An API key (header `x-api-key`) of a group that may only read the collection is enough. A new Metabase
  lets the group *All Users* change everything: set its collections to *View* first, or a key in any group can write.

## Run it

```bash
make -C analytics lint test-unit       # no Docker; test-unit starts with check-tables and check-metrics
make -C analytics test-integration     # Trino and Metabase in Docker, as in their charts; about 3 GB of memory;
                                       # and the column check on what duckdb-bronze, duckdb-silver and cdc-applier write
```

| Variable | Default | Meaning |
|---|---|---|
| `TEST_S3_ENDPOINT` | none | an S3 for the tests, with `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; without it a moto server is started |
| `ANALYTICS_TRINO_PORT`, `ANALYTICS_METABASE_PORT`, `ANALYTICS_MOTO_PORT` | 18085, 18086, 9121 | ports of the test's containers and moto |

`register_tables.py` needs `TRINO_URL` and `LAKE_GOLD_URI` (one `LAKE_<LAYER>_URI` for each layer that has
definitions). `publish_dashboards.py` needs `METABASE_URL`, `METABASE_ADMIN_EMAIL`, `METABASE_ADMIN_PASSWORD`,
`TRINO_HOST` and `TRINO_PORT`. `check_columns.py` reads the names of the ConfigMap `lake-config` (`LAKE_BUCKET`,
`LAKE_SILVER_URI`, `LAKE_QUALITY_URI`, `AWS_REGION`, `AWS_ENDPOINT_URL_S3`) and the keys that AWS programs read. With
`--lake s3://bucket` or `--lake <folder>` it needs none of the first three. What each exit code means is at the top of
each file.

## What keeps them true

| Check | When | Catches |
|---|---|---|
| [`check-tables`](#check-the-files), the first step of `make -C analytics test-unit` | every pull request that touches a definition or a pipeline | a mistake in the form of a file: keys, types, owners, key columns, place |
| `check-metrics`, also part of `make -C analytics test-unit` | every pull request that touches a metric, a definition or the business rules | a metric with a wrong name, owner, formula or rule, a card that names a wrong one, and a card with a copy of a formula |
| [test_table_definitions.py](../processors/duckdb/gold/tests/unit/test_table_definitions.py) runs the pipeline's jobs on a few rows and compares names, order, types and keys with the Parquet files they write | every pull request that touches a definition, a query or the gold processor | a changed query or definition, a measure that the business rules do not explain, a table without a definition |
| the [portal](../portal/server/tests/test_repository.py) reads them together with the pipelines | every pull request that touches a definition or a pipeline | a silver or gold table without a definition, a definition without a table, other keys than the job, a column that sounds personal without the mark |
| the [end-to-end test](../e2e/README.md#what-it-checks) compares the silver and gold files in the lake, asks Trino for every row of gold, and the dashboard for its totals | a pull request that affects the pipeline | a type that comes from the real source tables, or a gold table that Trino or Metabase cannot read |
| the task `check_columns` ([above](#columns-that-nobody-described)) | every night | a column that a source added, renamed or removed |

## Deployment requirements

No image: the charts run the files of `jobs/` in a plain Python image. The registration may create and drop tables in Trino
as the user `catalog-register`, and needs no access to the lake. The publishing needs the password of Metabase's
administrator, from a Secret. Both run only on kind.

The chart `pipeline-runtime` puts the column check into the ConfigMap `column-check`, and the pipeline runs it in
the image `duckdb-silver` as `silver-runner`: it reads `_runs/` and `silver/` and writes `quality/`.
