# analytics/: what the tables mean

One file per silver and gold table of the batch pipeline says which columns it has, what they mean and
who owns it. It is for people who want to know what they can ask, and for tools: the
[data portal](../portal/README.md) shows the definitions, and Trino needs the list of columns before it
can read the Parquet files of gold. Two jobs that use them are here too: one gives them to Trino, one reports the
columns of the lake that [nobody described](#columns-that-nobody-described).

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

## Columns that nobody described

A source can get a new column at any time. A bronze job that reads a whole table takes it along, silver keeps it, and
CDC adds it by itself. [jobs/check_columns.py](jobs/check_columns.py) makes that visible. It compares names, and reads no row:

| Table | Which columns it has | Compared with |
|---|---|---|
| silver, batch | the run record of the job ([silver spec](../processors/SILVER_JOB_SPEC.md#run-log)) | its definition |
| bronze, batch | the run record of the job ([bronze spec](../processors/BRONZE_JOB_SPEC.md#run-log)) | the definition of the silver table made from it, because bronze has none |
| kept by CDC | the schema in the log of the Delta table, as it is now | its definition; none exists yet |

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

## Run it

```bash
make -C analytics lint test-unit       # no Docker
make -C analytics test-integration     # Trino in Docker with the chart's configuration, about 1.5 GB of memory;
                                       # and the column check on what duckdb-bronze, duckdb-silver and cdc-applier write
```

| Variable | Default | Meaning |
|---|---|---|
| `TEST_S3_ENDPOINT` | none | an S3 for the tests, with `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; without it a moto server is started |
| `ANALYTICS_TRINO_PORT`, `ANALYTICS_MOTO_PORT` | 18085, 9121 | ports of the test's Trino and moto |

The registration needs `TRINO_URL` and `LAKE_GOLD_URI` (one `LAKE_<LAYER>_URI` for each layer that has definitions).

## What keeps them true

| Check | When | Catches |
|---|---|---|
| [test_table_definitions.py](../processors/duckdb/gold/tests/unit/test_table_definitions.py) runs the pipeline's jobs on a few rows and compares names, order, types and keys with the Parquet files they write | every pull request that touches a definition, a query or the gold processor | a changed query or definition, a measure that the business rules do not explain, a table without a definition |
| the [portal](../portal/server/tests/test_repository.py) reads them together with the pipelines | every pull request that touches a definition or a pipeline | a silver or gold table without a definition, a definition without a table, other keys than the job, a column that sounds personal without the mark |
| the [end-to-end test](../e2e/README.md#what-it-checks) compares the silver and gold files in the lake, and asks Trino for every row | a pull request that affects the pipeline | a type that comes from the real source tables, or a table that Trino cannot read (gold) |
| the task `check_columns` ([above](#columns-that-nobody-described)) | every night | a column that a source added, renamed or removed |

## Deployment requirements

No image. The chart `pipeline-runtime` puts the column check into the ConfigMap `column-check`, and the pipeline runs it in
the image `duckdb-silver` as `silver-runner`: it reads `_runs/` and `silver/` and writes `quality/`.

The chart `trino` runs the registration in a plain Python image. That job may create and drop tables in Trino as the user
`catalog-register`, and needs no access to the lake. It runs only on kind.
