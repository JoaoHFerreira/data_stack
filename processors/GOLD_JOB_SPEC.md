# Gold job spec, version 1

One gold job = several **silver** Parquet datasets → one SQL query → checks on the result → one
Parquet table in **gold**. The engine is [duckdb-gold](duckdb/gold/README.md). This page says how a
job works; **what the numbers mean** is in [docs/business-rules.md](../docs/business-rules.md), which
every gold query follows.

**DuckDB only, on purpose.** Bronze and silver have three engines because source tables can be
large. A gold table is a small aggregate: the query reads silver column by column and returns
thousands of rows, not millions. One engine also means one SQL dialect, so a query needs no
portable subset and no conformance suite. An aggregate that no longer fits in one pod is the moment
to add an engine to this spec.

```mermaid
flowchart LR
  S1[(silver/orders)] --> Q[query]
  S2[(silver/order_items)] --> Q
  Q --> C{checks}
  C -.->|what each check found| R[(quality/gold)]
  C -->|pass| G[(gold/daily_sales)]
  C -->|fail| X[exit 1, the table stays as it was]
```

## Invocation

`--job FILE` (YAML or JSON) or `--job-json '...'`, exactly one. Logs go to stderr; the last line of
stdout is the [result](#result-line).

| Exit | `status` | When |
|---|---|---|
| 0 | `ok` | the table was replaced |
| 1 | `failed` | a check with action `fail`, or no rows |
| 1 | `error` | I/O, a table or column that does not exist, any SQL error |
| 2 | `invalid` | the job: unknown key, wrong type, a query that is not one SELECT. Nothing was read |

## Job

```yaml
version: 1
inputs:                                    # name in the query -> silver dataset
  orders: {path: s3://lake/silver/shop/orders}
  order_items: {path: s3://lake/silver/shop/order_items}
query: |
  WITH items AS (                          -- one row per order BEFORE the join
      SELECT order_id, sum(quantity) AS units FROM order_items GROUP BY order_id
  )
  SELECT CAST(o.placed_at AT TIME ZONE 'UTC' AS DATE) AS day,
         o.currency,
         count(*) AS orders,
         CAST(sum(i.units) AS BIGINT) AS units,
         CAST(sum(o.grand_total) AS DECIMAL(18, 2)) AS amount
  FROM orders AS o LEFT JOIN items AS i USING (order_id)
  GROUP BY ALL
keys: [day, currency]                      # one row per combination, never NULL
quality:
  rules:
    - {type: range, column: amount, min: 0, action: fail}
  results: {path: s3://lake/quality/gold, run_id: scheduled__2026-12-19}
target: {path: s3://lake/gold/shop/daily_orders}
```

| Key | Default | Meaning |
|---|---|---|
| `version` | required | `1` |
| `inputs.<name>.path` | required | a silver dataset: local path, `file://` or `s3://`. `<name>` is snake_case and is the table's name in the query |
| `query` | required | exactly one `SELECT` (a `WITH` is fine), in DuckDB SQL |
| `keys` | required | the grain of the table. Always checked as `not_null` and `unique`, action `fail` |
| `quality.rules` | `[]` | more checks on the result, see [Checks](#checks) |
| `quality.allow_empty` | `false` | `true` accepts a result without rows |
| `quality.results.path` | none: nothing is kept | directory that keeps what every check found, see [Stored results](#stored-results). Every gold job can use the same one; it is not inside an input or the target, or around one |
| `quality.results.run_id` | a new id in each process | the caller's name for the run, the same for each attempt: a retry replaces the result of the attempt before it. In Airflow: `"{{ run_id }}"` |
| `target.path` | required | the gold table: a folder of its own, not inside an input or around one |
| `target.compression` | `snappy` | `snappy`, `zstd`, `gzip`, `none` |
| `s3.endpoint_url`, `s3.region`, `s3.allow_http` | the `AWS_*` variables | one block for all inputs, the target and the results; same fallbacks as in [the silver spec](SILVER_JOB_SPEC.md#s3-settings-from-the-environment) |

Unknown keys are an error. Credentials are never in the job: the AWS default credential chain
finds them, as in silver.

## Inputs

- Plain Parquet datasets, as the silver engines write them. Partition columns (`col=value` folders)
  are strings. Names that start with `_` or `.` are skipped.
- **A Delta table is refused** (a folder with `_delta_log`, which is what [CDC](../cdc/README.md)
  writes): its Parquet files still hold the rows that were updated or deleted, so reading them as
  plain Parquet gives wrong numbers without an error.
- An input without Parquet files is an error, not an empty table.

## Query

- It sees the inputs and nothing else: no files, no network, no DuckDB extensions.
- The session time zone is UTC. Write `AT TIME ZONE 'UTC'` anyway when you take a day or a month
  from a timestamp, so that the query is also right in somebody's own DuckDB shell.
- **Aggregate before you join.** An order joined to its items and to its refunds appears once per
  pair, and its money is added up as many times. Reduce each table to one row per join key first.
- **Cast what you add up.** `sum()` of integers is a `HUGEINT`, which Parquet does not have: written
  as it is, it becomes a floating-point number. The job stops and asks for a cast. Use `BIGINT` for
  counts and units and `DECIMAL(18, 2)` for money.
- Column types allowed in the result: `VARCHAR`, `INTEGER`, `BIGINT`, `DOUBLE`, `DECIMAL`,
  `BOOLEAN`, `DATE`, `TIMESTAMP` (stored in UTC).

## Checks

They run on the result, before anything is written. The format is that of the
[silver rules](SILVER_JOB_SPEC.md#rules): `not_null`, `unique`, `accepted_values`,
`range`, `regex` and `expression`, with the same names and the same treatment of NULL.

One difference: the actions are only `fail` (the default) and `warn`. A gold row is a total, not a
record: without it the table would be wrong, so there is no `drop` and no `quarantine`.

## Stored results

With `quality.results`, a run writes one small Parquet file to `quality.results.path`, with one row for each
entry of the result line's `quality`: the checks on `keys` and every rule, also those without violations. The
columns, their types and the file name are those of the
[silver results](SILVER_JOB_SPEC.md#stored-results), so that one query reads both layers. In a gold result:

- `started_at` is the value of `_gold_processed_at`, and `engine` is `duckdb`.
- `rows_out` is the number of rows of the query's result, which is what the checks read. When a check stopped the
  job, they were not written. The other row counts are NULL: a gold job has several inputs, and it never rejects
  a row. NULL says that, and 0 would say that it looked and found none.
- `status` is `failed` and `error` has the reason when a check with action `fail` stopped the job, **or when the
  result had no rows**. In that case every row of the file can have 0 violations: read `status`, not only
  `violations`.

The rest follows from "a failed job leaves the table as it was":

- **A check that fails still stops the job before it replaces the table, and its result is stored too.** That is when
  somebody looks.
- The result is stored **before** the table is replaced. When it cannot be stored, a job that passed its checks ends
  with status `error`, exit 1, and the previous table is still there. A job that a check stopped keeps status `failed` and its
  message, which then ends with `; its result could not be stored: <reason>`.
- So `ok` means that the checks passed. When the table cannot be written after that, the run is an `error` and the stored
  result still says `ok`; the retry replaces it.
- A run that ends with status `error` or `invalid` before its checks has no verdict and stores nothing.
- The file uses the job's `s3` block and `target.compression`. The result line does not change.

**One folder per layer**, `quality/silver` and `quality/gold`, although the files could share one: the role that builds gold
may then add its own results without being able to change those of silver
([rights](../k8s/RUNTIME_CONTRACT.md)).

An image built before this block existed refuses it as an unknown key (exit 2): deploy the image first, then use it in
a pipeline. How to query the results: [airflow/README.md](../airflow/README.md#quality-results).

## Target

The result, sorted by `keys`, plus `_gold_processed_at` (timestamp, UTC: the start of the run).

The table is **one file with a fixed name**, `part-00000.parquet`, and every run replaces it:

- A job that fails, in the checks or while writing, leaves the previous table as it was.
- The replacement is one operation (one S3 object, or a rename on a local disk). Silver writes new
  files and then deletes the old ones, so for a moment a reader can find both and count twice; that
  window **does not exist inside one gold table**, because there is only ever one file.
- It does exist **between tables**: each is replaced by its own job, so for some minutes a new
  `daily_sales` can stand next to yesterday's `product_sales`.
- A query engine that lists the file and opens it after the replacement can fail or be asked to
  retry. It cannot return a mixture.
- Another Parquet file in the folder stops the job: readers would add its rows to the table.

## Result line

```json
{"status": "ok", "engine": "duckdb", "layer": "gold", "target": "s3://lake/gold/shop/daily_orders",
 "inputs": {"orders": {"path": "s3://lake/silver/shop/orders", "rows": 1200}},
 "rows_out": 90, "quality": [{"rule": "unique:day,currency", "action": "fail", "violations": 0}],
 "files": ["part-00000.parquet"], "started_at": "...", "finished_at": "..."}
```

`failed`, `error` and `invalid` have `error` with the reason; `failed` also has the counts.
