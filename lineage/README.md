# lineage/: where a column or a row comes from

`stack-lineage` is a command line tool. It reads the jobs of the batch pipelines
([bronze spec](../processors/BRONZE_JOB_SPEC.md), [silver spec](../processors/SILVER_JOB_SPEC.md),
[gold spec](../processors/GOLD_JOB_SPEC.md)) and of the [CDC applier](../cdc/CDC_SPEC.md), and answers two
questions about the lake: which columns are behind a column, back to the source, and what happened to one
row. It has no server and sends nothing. Why it works this way: [the lineage design](../docs/detailed-todo/lineage.md).

When the inputs do not prove an answer, it prints **unknown** and the reason. It never guesses.

## Follow a column

```bash
cd lineage
uv run stack-lineage columns silver.commerce.orders grand_total \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

```text
s3://lake/silver/commerce/orders  grand_total
  <- s3://lake/bronze/commerce/orders  grand_total  [transformation: cast to decimal(12,2), empty_to_null if it is a string, its type is not known]
     <- postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders  grand_total  [unchanged]
rows decided by:
  s3://lake/bronze/commerce/orders  grand_total  [rule range:grand_total (quarantine)]
  s3://lake/bronze/commerce/orders  order_id  [deduplicate key]
  ...
```

The last part lists the columns that do not give the value but decide which rows are there.

## Which jobs, and how much is known

| Option | What it reads | What it can answer |
|---|---|---|
| `--pipeline FILE` | a pipeline YAML; Airflow Variables take the default written in it, or `--var NAME=VALUE` | the columns the job names |
| `--job FILE` | one job file | the same |
| `--cdc FILE` | the values of the [cdc-applier chart](../k8s/charts/cdc-applier/values.yaml), or a job file of the applier | tables written by CDC, see [below](#tables-written-by-cdc) |
| `--read-lake` with one of them | also the column names and types of the bronze files, of the CDC tables and of the inputs of gold, never a row | every column |
| `--record FILE_OR_FOLDER` | the run records that jobs keep with `run_log` ([bronze](../processors/BRONZE_JOB_SPEC.md#run-log), [silver](../processors/SILVER_JOB_SPEC.md#run-log)), copied to disk | every column, as it was in the latest run that wrote the table |

Most jobs have no `select`, so the job alone does not list the columns it keeps: the others are
`unknown` until one of the last two options is used. With `--read-lake`, the tool needs read access to bronze,
and takes the S3 settings and credentials that the engines take.

Other reasons for `unknown`:

- a bronze `query` that uses an unqualified column in a join, `SELECT *` over two tables, a function
  the SQL parser does not know, `LATERAL`, a recursive `WITH`;
- a filter outside the portable SQL subset of the silver spec, because the engines read it
  differently;
- a job with a key this tool does not know, or a template that only Airflow can fill, such as `{{ ds }}`.

`append` and `merge` tables also hold rows of earlier runs. The answer is about the job that is
given; for older rows, use the record of their run.

## Gold tables

```bash
uv run stack-lineage columns gold.commerce.delivery_performance on_time \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

```text
s3://lake/gold/commerce/delivery_performance  on_time
  <- s3://lake/silver/commerce/shipments  delivered_at  [only decides, conditional]
     <- s3://lake/bronze/commerce/shipments  delivered_at  [transformation: cast to timestamp]
  ...
rows decided by:
  s3://lake/silver/commerce/shipments  shipped_at  [WHERE]
  s3://lake/silver/commerce/shipments  warehouse_id  [JOIN USING]
  ...
```

A gold table is one DuckDB query, and the tool reads that query. It keeps two things apart:

- **The value.** The columns that it is made of, and the ones that `only decide` it: the condition of a
  `CASE` or a `FILTER`, the order of a window function. `count(*)` comes from no
  column: only the rows change it.
- **The rows.** The columns in `WHERE`, `JOIN`, `GROUP BY` and the like: which rows and groups there are.

DuckDB finds a name by rules that depend on which columns the table has. For example, after
`SELECT *, ... AS kind FROM orders`, the name `kind` means the column of `orders`, if it has one. So some
answers are `unknown` until the columns of silver are known: from `--read-lake`, from a run record of the
silver job, or because the query lists its columns instead of using `*`.

The tool names what the query reads, and does no algebra: when a value is added in one place and
subtracted in another, it is still an input. A name is printed in lower case when the columns of silver
are not known. Not supported, so `unknown`: `* EXCLUDE`, `COLUMNS()`, `unnest`, `PIVOT`, lambdas, `SEMI`, `ANTI`
and `ASOF` joins, and functions that the SQL parser does not know.

## Tables written by CDC

```bash
uv run stack-lineage columns silver.sales.customers email --read-lake \
  --cdc ../k8s/charts/cdc-applier/values.yaml --connectors ../k8s/charts/kafka/values.yaml
```

```text
s3://lake/silver/sales/customers  email
  <- postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.crm.customers  email  [unchanged]
rows: every input row stays
```

The applier copies each column under its own name, so there is one step from silver to the source. Two
things are not in its job, and each has an option:

- **Which table.** The job names a Kafka topic; only the Debezium connector says which server and database
  are behind it. `--connectors` takes the values of the kafka chart (these are the names that the batch
  pipelines use too), an instance file of [cdc/connectors](../cdc/connectors), or the JSON that
  `cdcctl render` prints. Without it, or when the connector lists its tables with a regular expression or
  sets a property this tool does not know, such as a transform, the source is `unknown`.
- **Which columns.** The job names none. `--read-lake` takes them from the log of the Delta table, not from its
  files, because some of those are old. Without it, a column is `unknown`, and the reason says what it would be.

The change log in bronze is covered too: its `value` holds the whole row, so it comes from every column.

## Follow a row

```bash
export DUCKDB_SILVER_CMD="uv run --project ../processors/duckdb/silver duckdb-silver"
uv run stack-lineage row silver.commerce.orders order_id=42 --engine duckdb \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

The key can be given in the names and values of the silver table, of the bronze dataset
(`row bronze.commerce.orders order_id=42`) or of the source table (`row commerce.sales.orders ...`).
Use bronze when a value changed on the way or could not be converted: bronze may have `'2 '` where
silver has `2`. A real answer is in [airflow/README.md](../airflow/README.md#where-a-column-or-a-row-comes-from).

| Answer | Meaning |
|---|---|
| in silver | the silver row, the bronze row and the source row it was copied from |
| in the quarantine, dropped by a rule | with the rules, also the ones whose reason was written nowhere (`drop`) |
| lost to deduplication | with the bronze row that was kept, and the values that decided |
| removed by a filter, not read | with the filter, or `source.where` |
| it stops the job | the row breaks a rule with action `fail` |
| no row with this key in bronze | created or deleted in the source around that run, or left out by the bronze query |
| unknown | what the job does now is printed, but the lake does not confirm that the real run did it |

**How it knows.** It copies the bronze rows to a temporary folder and runs the same silver job on them,
with every rejection sent to a quarantine and without limits. So the engine gives the reason. Then it
compares: the result must be the silver table that exists, row by row. If it is not (the job changed,
bronze was loaded again, the job failed), the answer is `unknown` with the cause.

**What it needs.** The command of a silver engine in `DUCKDB_SILVER_CMD`, `SPARK_SILVER_CMD` or
`RUST_SILVER_CMD`, or on the `PATH`. `--engine` replaces the engine that the pipeline names; all three
are tested. It reads the whole bronze and silver tables and runs the job up to a few times, so expect it
to take a few times as long as the job. The copy has the rows of the table, personal data included: it is
deleted at the end, and `--work-dir` says where it goes. The answer shows only the key and the columns that
order the deduplication.

**What it cannot tell.**

- Rows of earlier runs. Bronze, silver and quarantine are replaced by each run. If silver still holds
  rows of a bronze run that is gone, it says so. A quarantine in `append` mode keeps older rejections,
  which are listed as such. On AWS, replaced files can be restored for some days
  ([terraform/modules/lake](../terraform/modules/lake/README.md)).
- Whether the source row still exists: the source database is not read, only named.
- Which of two rows that are equal in every column was kept: they are interchangeable.
- In a `merge` or `append` table, only the row itself is compared, because the table also holds other runs.
- A job that uses the column `_source` in a rule or a filter is refused, because the copy marks its rows there.
- A row of a gold table stands for many rows, so `row` refuses gold tables.
- CDC tables have no silver job to run again, so `row` refuses them too. Their rows carry
  `_cdc_position`; what the tool would need is in [the
  design](../docs/detailed-todo/lineage.md#cdc-tables).

## OpenLineage events

```bash
uv run stack-lineage events --read-lake --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

One JSON event per line: a `RunEvent` for a `--record` (`FAIL` and without outputs when a quality gate
stopped the run), a `JobEvent` for a job that was not run, and for each table of `--cdc`. They
carry `schema` and `columnLineage` 1-2-0, and are checked in the tests against the schemas that
OpenLineage publishes. A reader that knows only
`fields` (DataHub, OpenMetadata and Marquez today) loses the columns that decide the rows, which are
in `dataset`.

What is unknown is left out of `columnLineage` and listed in a facet of our own,
`dataStack_lineageGaps` ([schema](schemas/DataStackLineageGapsDatasetFacet.json)). A generated
column, such as `_silver_processed_at`, is there with no input: "from no column" and "unknown" are
different answers.

## Deployment requirements

None: it is not deployed and has no image. To run it: Python and `uv`, and with `--read-lake` read
access to bronze, to the silver tables that gold reads, and to the `_delta_log` folders of the CDC
tables (`s3:ListBucket`, `s3:GetObject`). To follow rows also read access to silver and the quarantine,
and a silver engine.
