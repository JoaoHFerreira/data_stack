# lineage/: where a column or a row comes from, and what uses it

`stack-lineage` is a command line tool. It reads the jobs of the batch pipelines
([bronze spec](../processors/BRONZE_JOB_SPEC.md), [silver spec](../processors/SILVER_JOB_SPEC.md),
[gold spec](../processors/GOLD_JOB_SPEC.md)) and of the [CDC applier](../cdc/CDC_SPEC.md), and the
[dashboards](../analytics/README.md#dashboards), and answers three questions: which columns are behind a column
or a number on a dashboard, back to the source; what uses a column, up to the dashboards; and what happened to
one row. It has no server and sends nothing. Why it works this way: [the lineage design](../docs/detailed-todo/lineage.md).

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

## A name that is not right

```bash
uv run stack-lineage columns silver.commerce.orders gran_total \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

```text
s3://lake/silver/commerce/orders  gran_total
  unknown: the job has no `select`, and neither a result line nor the bronze files were given
gran_total is not a column that this job names. Did you mean grand_total?
rows decided by:
  ...
```

The answer stays `unknown`: the job copies columns without naming them, so the tool cannot prove that there is no
`gran_total`. It only says what it knows, and never answers for the suggested name instead. With `--tables`, and a
definition of that table that does not list the name, it says `is not in the definition of this table`. When all
columns are proven, such as with `--read-lake`, a wrong name is an error: `has no column ...`. A misspelled
table, file or key of a row also gets the nearest name, if one is near.

## Answers as data

`columns`, `row` and `uses` take `--json`. The answer is one JSON object on one line of stdout, made from the same
answer as the text. Warnings and errors go to stderr, one JSON object per line. The command above with `--json`,
here on several lines and without what decides the rows:

```json
{"format": 1, "command": "columns",
 "dataset": "s3://lake/silver/commerce/orders", "column": "gran_total", "status": "unknown",
 "unknown": "the job has no `select`, and neither a result line nor the bronze files were given",
 "note": "gran_total is not a column that this job names. Did you mean grand_total?",
 "didYouMean": ["grand_total"],
 "rows": {"decidedBy": [], "unknown": []},
 "unreadJobs": []}
```

| Exit code | Meaning | stderr with `--json` |
|---|---|---|
| 0 | answered, also when the answer is `unknown` | empty, or a `{"warning": {"job", "unknown"}}` per job that could not be read |
| 1 | cannot be served: no such file, table or column, or the lake cannot be read | `{"error": {"message", "didYouMean"}}` |
| 2 | wrong usage | the same |

Every object has `format`. A program should ignore fields that it does not know: fields may be added. A field
that is renamed or removed, or gets another meaning, raises `format`. Reasons, notes and messages are sentences
for people, whose words can change: decide by `status`, `outcome` and the exit code.

`unreadJobs` in an answer lists the jobs that could not be read: the answer may then miss something. A dataset is
written as in the text, and can be given back to the tool.

| Command | Fields |
|---|---|
| `columns DATASET COLUMN` | `dataset`, `column`, `status`, and by status: `traced` has `from`, the columns behind it, each with `how` and its own `status` and `from`; `unknown` has `unknown`, the reason; `no_input` has `origin` (a generated column, or a constant); `start` is where no given job writes it. Also `note` and `didYouMean` for a name that no job has, and `rows`: `decidedBy` and `unknown`, both empty when every row stays |
| `columns [DATASET]` | `datasets`, each with `columns` (one step back), `otherColumnsUnknown` and `rows` |
| `uses` | `dataset`, `column`, `tables` and `cards` with `value`, `decidesValue`, `decidesRows`, `readsTable` and `unknown`; `cards` is `null` without `--dashboards`; `notLookedAt`, and `note` and `didYouMean` |
| `row` | `dataset`, `key` as asked, and `answers`: `kind` is `batch` or `live`, with `rows`. Each has `outcome` (for code), `answer` (as in the text), `source`, and what proves it |

`how` has the words of OpenLineage's column lineage: `type` (`DIRECT`, or `INDIRECT` when the column only
decides), `subtype` (`null` when it is not proven), `description` and `masking`.

`outcome` of a batch row: `kept`, `deduplicated`, `filtered`, `not_read`, `dropped`, `quarantined`, `failed` or
`unknown`; with `unknown`, `jobWouldSay` is what the job does now. Of a live row: `kept`, `behind`, `marked`,
`deleted`, `not_applied`, `removed` or `unknown`. Their meaning is in the tables [below](#follow-a-row).

**Values of a row** are `{"column", "type", "value"}`. No digit is lost:

| `type` | `value` |
|---|---|
| `null`, `boolean`, `text` | as JSON has it |
| `integer` | a number; a string when it is above 2^53, which many readers would round |
| `float` | a number; `"nan"`, `"inf"` or `"-inf"` as a string |
| `decimal` | a string with every digit and no exponent |
| `date`, `time`, `timestamp` | a string; a timestamp is in UTC, as in the text |
| `bytes` | base64 |
| `list`, `object` | a list or an object whose values follow these rules |

**Secrets.** The S3 keys of the environment, a user and password inside an address and `password=...` are printed as
`***`, in text and in JSON.

## Which jobs, and how much is known

| Option | What it reads | What it can answer |
|---|---|---|
| `--pipeline FILE` | a pipeline YAML; Airflow Variables take the default written in it, or `--var NAME=VALUE` | the columns the job names |
| `--job FILE` | one job file | the same |
| `--cdc FILE` | the values of the [cdc-applier chart](../k8s/charts/cdc-applier/values.yaml), or a job file of the applier | tables written by CDC: [columns](#tables-written-by-cdc) and [rows](#follow-a-row-of-a-live-table) |
| `--tables FOLDER` with one of them | the [definitions of the tables](../analytics/README.md#format), which list the columns; for a table that is not read from the lake | gold and dashboards without access to the lake, as far as the definitions are right |
| `--read-lake` with one of them | also the column names and types of the bronze files, of the CDC tables and of the inputs of gold, never a row | every column |
| `--record FILE_OR_FOLDER` | the run records that jobs keep with `run_log` ([bronze](../processors/BRONZE_JOB_SPEC.md#run-log), [silver](../processors/SILVER_JOB_SPEC.md#run-log)), copied to disk | every column, as it was in the latest run that wrote the table |

Most jobs have no `select`, so the job alone does not list the columns it keeps: the others are
`unknown` until one of the last three options is used. With `--read-lake`, the tool needs read access to bronze,
and takes the S3 settings and credentials that the engines take.

**"If it is a string, its type is not known".** `trim: true`, `empty_to_null: true` and `null_values` change every
text column and no other, and the job does not say which columns are text. So a type decides what the answer is, and
the tool takes it only from where it is proven:

| Given | Types that are known |
|---|---|
| a silver job and `--read-lake` | all, from the bronze files. The answer is about the job, for bronze as it is now |
| a silver job and the record of a bronze run | all, as that run wrote them |
| the record of a silver run | of the columns that the job does not cast. The record has the type after the cast, not before |
| the record of a silver run and `--read-lake` | all, while the silver files are of that run and bronze still holds the load they were made from. That is so when all rows of both have the same `_ingested_at`; the statistics in the files say it, no row is read |

In every other case the answer keeps the condition, for example when bronze was loaded again since: a column can have
had another type before. A column that a step names, such as `trim: [name]`, is text, or the job would have failed.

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
answers are `unknown` until the columns of silver are known: from `--read-lake`, from `--tables`, from a run record of the
silver job, or because the query lists its columns instead of using `*`.

The tool names what the query reads, and does no algebra: when a value is added in one place and
subtracted in another, it is still an input. A name is printed in lower case when the columns of silver
are not known. Not supported, so `unknown`: `* EXCLUDE`, `COLUMNS()`, `unnest`, `PIVOT`, lambdas, `SEMI`, `ANTI`
and `ASOF` joins, and functions that the SQL parser does not know.

## Dashboards

```bash
uv run stack-lineage card "Average order value" \
  --dashboards ../analytics/dashboards --metrics ../analytics/metrics --tables ../analytics/tables \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

```text
Sales and deliveries/Average order value  average_order_value
  <- s3://lake/gold/commerce/daily_sales  gross_amount  [aggregation]
     <- s3://lake/silver/commerce/orders  subtotal  [aggregation]
        <- s3://lake/bronze/commerce/orders  subtotal  [direct: empty_to_null if it is a string, its type is not known]
           <- postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders  subtotal  [unchanged]
  ...
rows decided by:
  s3://lake/gold/commerce/daily_sales  currency  [WHERE]
```

Without a name, `card` lists every card, one step back. `--dashboards` takes a file or a folder.

A card can take a number by its name, `metric(on_time_share)`. `--metrics` gives the folder with the
[formulas](../analytics/README.md#a-number-by-its-name); without it such a card is `unknown`, and says so.

A dashboard here is a [file in Git](../analytics/README.md#dashboards), which the metabase chart publishes. So the
tool reads the files, and needs no Metabase and no key. **It does not see what people make in Metabase itself.** Every
card in the files is SQL, in the dialect of Trino, and is read by the same parser as gold. The names follow
Trino's rules, which differ from DuckDB's: in `ORDER BY` an output name wins, and `GROUP BY` does not know it.

A card, or one of its columns, is `unknown` with the reason when it has no `sql` (such as a question made in the editor),
cannot be parsed, uses a function that the parser does not know, uses something of Metabase other than the variable of the
filter (`[[ ... ]]`, `{{#12}}`), or reads a table that is not written as `<layer>_<domain>.<table>` or that no
given job writes. A `*` is every column of the table: of its definition with `--tables`, because Trino has exactly
these, else of the job that writes it.

## What uses a column

```bash
uv run stack-lineage uses commerce.sales.orders channel \
  --dashboards ../analytics/dashboards --metrics ../analytics/metrics --tables ../analytics/tables \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

```text
postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders  channel
tables:
  ...
  s3://lake/gold/commerce/daily_sales
    value: channel
    decides which rows count
cards of dashboards:
  Sales and deliveries/Net sales
    decides which rows count
  ...
  Sales and deliveries/Net sales per channel
    value: channel
    decides which rows count
not looked at: questions and dashboards that somebody made in Metabase itself, ...
```

Ask this before you change a column. The table can be one of a source database, of bronze, silver or gold. Without a
column, it says what reads the table. All ways are followed, through every job in between:

| Line | Meaning |
|---|---|
| `value` | these columns are made from it |
| `only decides the value` | it is in a condition: these columns can change although they are not made from it |
| `decides which rows count` | a filter, a join, a grouping or a deduplication uses it, here or in a table before |
| `cannot tell` | something on the way is unknown, with the place and the reason. **It can use the column** |
| `nothing names this column` | a typing error, or a column that every job copies and none needs. The columns of a source database are not read, so the tool cannot tell which. A near name is suggested |

"Decides" says that it is part of the condition, not that every change has an effect. `none` is about the files that
were given: give the applier (`--cdc`, `--connectors`) too when live tables matter. Not listed: a rule with `warn` or
`fail` that checks the column (a `fail` stops the job, and later tables stay as they are), and the quarantine and the change log,
which go with their table.

## Tables written by CDC

```bash
uv run stack-lineage columns silver.sales.customers segment --read-lake \
  --cdc ../k8s/charts/cdc-applier/values.yaml --connectors ../k8s/charts/kafka/values.yaml
```

```text
s3://lake/silver/sales/customers  segment
  <- postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.crm.customers  segment  [unchanged]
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

Tables written by CDC have no silver job to run again. For them the same command works in another way:

## Follow a row of a live table

```bash
uv run stack-lineage row silver.sales.orders order_id=42 \
  --cdc ../k8s/charts/cdc-applier/values.yaml --connectors ../k8s/charts/kafka/values.yaml
```

```text
s3://lake/silver/sales/orders  (version 41)
  order_id=42: in silver
    silver: part-00000-<uuid>-c000.zstd.parquet, written at 2026-12-23T01:27:22.427986Z
    made by: update (u), source time 2026-12-23T01:27:20.060000Z, position 00000000000451699536.001797989240060
    event: topic cdc.sales.commerce_pg.sales.orders, partition 0, offset 5
      kept in s3://lake/bronze/cdc/sales/orders/_ingest_date=2026-12-23/part-00000-<uuid>.parquet
      not in it, so from an earlier change: notes
    source: postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders  order_id = 42  (not read: it may have changed or gone since)
    changes of this key in the change log, which starts on 2026-12-20:
      insert (c), source time 2026-12-22T19:04:11.512000Z, partition 0, offset 1
      update (u), source time 2026-12-23T01:27:20.060000Z, partition 0, offset 5
```

A live table keeps one row per key and overwrites it, so the answer is about the **last change** of the row.
The key can be given for the silver table, for its change log or for the source table; if a batch pipeline also reads that
source table and is given with `--pipeline`, both answers are printed.

| Answer | Meaning |
|---|---|
| in silver | the change that made the row, and the row of the source |
| in silver, marked as deleted | `delete_mode: soft`: the delete is known, the other columns are from before it |
| in silver, but the change log holds a later change | not applied yet, or the table is past it and does not show it, with the possible cause |
| not in silver: deleted in the source | the delete event; or, without a change log, the version of the table that removed the row |
| not in silver yet | the change log has the change, and the table has not reached its offset |
| something else than the applier removed it | with the version of the table and its operation, such as `DELETE` |
| unknown | nothing that is left explains it, or two of the facts contradict each other |

**How it knows.** Three things are stored, and each can be missing:

1. **The row** says which operation wrote it, its place in the log of the source database (`_cdc_position`) and when.
2. **The change log**, if the job has one (`changelog`), holds every message with its partition and offset. The applier
   writes the same time on a row and on the messages of its batch, so the message is found exactly, also when Debezium
   sent the same change twice. In the chart only `orders` has a change log; for the other tables partition and offset are
   unknown, because they are not on the row.
3. **The older versions of the Delta table** show a deleted row until vacuum removes their files. A row that is gone is
   looked up in at most `--look-back` versions (default 1000).

How far the table has applied a partition is read as the applier reads it: from the transaction ids of the table, and
after a Delta `RESTORE` from those of the restored version ([CDC_SPEC.md](../cdc/CDC_SPEC.md), "Delivery guarantees").
The answer says so when that version cannot be read.

**What it cannot tell.**

- **What is still in Kafka.** Kafka is not read. "In silver" does not say that the row is up to date.
- **The change behind a snapshot row** (`r`): the row was copied as it was, and who changed it before is not known. A
  row of an incremental snapshot has no place of its own either; its position ends with `~`.
- **A changed key, without a change log.** The source sends it as a delete and an insert. With a change log both halves have
  the same position, and the answer names the other key. Without it, a delete or an insert can be either.
- **A row by a column that is not the key.** The row that has the value now is found. If none has it, the value may have
  changed, so the answer is `unknown`, not deleted.
- **Old history.** The change log starts when it was switched on, and vacuum and `--look-back` limit the versions. The
  answer says how far it looked.
- **`TRUNCATE`.** The connectors skip it, so the rows stay in silver.
- A table with a partition column that is not in the key: older versions of the applier did not find the old row when that
  column changed, nor on a delete. Where such rows are left, the tool shows both and says which one is newer.
- With `skipped.operations`, `snapshot.mode` or `auto_offset_reset: latest`, rows can be left out on purpose; for a row
  that is not found, the answer repeats what the connector and the job say.

**What it needs.** Read access to the files of the table, its `_delta_log` and its change log; no engine, and nothing is
copied. It prints the key and the columns of the applier. It never prints another value of the row, but it does read the
event, to name the large columns that PostgreSQL did not send. The change log has one small file per batch of the
applier, until the nightly `--maintenance` merges the days that are over. All files are read, so a busy table whose log
is not merged takes minutes. A question asked during the merge can fail because a file is gone: ask again.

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

## Tests

```bash
make -C lineage lint test-unit      # no engine, no network
make -C lineage test-integration    # needs Docker
```

The integration tests run the DuckDB engines and `cdc-applier` on local files. They also start a Trino in Docker, of
the image that the [Trino chart](../k8s/charts/trino/README.md) runs, on 127.0.0.1, and remove it at the end: what
the tool says about the SQL of a card is compared with what Trino answers. Without Docker these tests fail; they are
never skipped. `LINEAGE_TRINO_URL` uses a Trino that runs already instead.

## Deployment requirements

None: it is not deployed and has no image. To run it: Python and `uv`, and with `--read-lake` read
access to bronze, to the silver tables that gold reads, and to the `_delta_log` folders of the CDC
tables (`s3:ListBucket`, `s3:GetObject`). To follow rows also read access to silver and the quarantine,
and a silver engine; for live tables read access to them and to their change log, and no engine.
