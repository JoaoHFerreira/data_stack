# Lineage design: columns and rows

**Status: being built; the [steps](#steps) say what exists.** The owner's side of the
[first question](#what-the-owner-decides) is settled: the contract change is accepted. No catalog
and no Airflow provider for now. The tool is [lineage/](../../lineage/README.md).

This design answers two questions:

- **Column:** where does this dashboard column come from, back to the source database?
- **Row:** which source row and which run made this silver row, and if a source row is missing from
  silver, why?

**In short.** A job knows which run it is and which column it made from which, and today that is
lost. So each job prints it, and keeps that line in the lake. A small
command-line tool answers the questions from those records, with no server. A catalog such as
DataHub can be fed later from the same records. No edge is stored per row: the rows already carry
enough.

## What the owner decides

| # | Question | Recommendation |
|---|---|---|
| 1 | Is the [contract change](#the-contract-change) accepted? Three facts on each job's result line, and an optional place to keep it | yes: it only adds, and history that was not recorded cannot be recreated |
| 2 | A tool to show lineage: none yet, DataHub, or OpenMetadata? | none yet; try DataHub when Metabase reads the lake ([why](#the-tool-that-shows-it)) |
| 3 | Keep older copies of the tables, to trace last week's rows? | not now: on AWS old files stay 30 days; decide it with incremental loads (roadmap chapter 2) |
| 4 | How long are run records kept? | no expiry for now: they are small, hold no rows, and a merged table can hold rows of a very old run |
| 5 | Keep the raw change log for every CDC table? | only where history is needed: it also keeps personal data that the source has deleted |

## The design

```mermaid
flowchart LR
  SRC[(source tables)] --> B[bronze job] --> BR[(bronze)] --> S[silver job] --> SI[(silver)]
  SRC --> CDC[cdc-applier] --> SD[(silver Delta<br/>+ change log)]
  B -. "result + job" .-> R[(run records<br/>_runs/)]
  S -. "result + job" .-> R
  R --> L[lineage tool]
  BR -. "rows of one key" .-> L
  SD -. "schema, change log" .-> L
  L --> A[answer in the terminal]
  L -. "later: OpenLineage events" .-> D[catalog, e.g. DataHub]
  SI --> G[gold job] --> GO[(gold)] --> M[cards in Metabase]
  M -. "SQL in Git" .-> L
  M -. later .-> D
```

- **Processors** state facts: the run, and the bronze name of each output column.
- **The lineage tool**, a new Python component, reads the job in the record and says *how* each
  column was made. One tool serves all three engines, because the job means the same on each.
- **Airflow** needs no change except the path in the YAML.

### Columns: what a prototype showed

A throwaway generator was run on the jobs of `commerce__lake_daily` and of the conformance suite.

| Case | From the job alone | With the bronze columns |
|---|---|---|
| the four silver jobs of `lake_daily` | 23 of 61 business columns: none of them has a `select` | all 61 |
| the conformance cases that write silver | 2 of 22 are complete | all 22 give the same output columns, in the same order, as the golden files |
| `empty_to_null: true` | unknown: it changes only string columns | known from the types |
| `snake_case: true` | the bronze name cannot be guessed back | known |
| `filters`, `where`, `expression` rules | found with the parser sqlglot | the same |
| bronze `query` with `SELECT *`, or a join with unprefixed columns | unknown | known with the **source** schema |

For example, in the `orders` job:

```text
grand_total  <- grand_total   cast decimal(12,2)
currency     <- currency      empty_to_null, uppercase
_record_hash <- 26 columns    sha256
rows decided by: grand_total (range rule), order_id and updated_at (deduplicate)
```

So the review of the gaps was right that the job is not enough, but not that
output columns solve it: with `snake_case`, the bronze name must be there too. Hence `source`.

The same can be done with no contract change, by reading the schemas of the bronze files. That is
the fallback for tables written before the change. It is not the main way because it sees only the
latest run, and it gives the lineage tool access to the data itself.

A bronze `query` stays partly unknown: the tool parses it, and prints "unknown" where it would have
to guess. Bronze `table` jobs keep every name, so their mapping is exact.

### Rows: what they already carry

| Question about a silver row | Answer from |
|---|---|
| which silver run | `_silver_processed_at` = `processed_at` of one record. The file name works too, except after `merge`, which rewrites old rows into new files |
| which bronze run | `_source` and `_ingested_at` = `ingested_at` of one record |
| which bronze row | the bronze rows with the same key and `_ingested_at` |
| which source row | the table in `_source` and the key. The source may have changed since |

**Why is a source row not in silver?** The tool copies the bronze rows and runs the
**same job on the same engine** on them, into a temporary folder, with `drop` changed to
`quarantine` and the limits removed. The engine then gives the reason itself; no rule is written a second time.
Built this way, and tested on DuckDB, Spark and Rust:

| What happened to the row | What the second run shows |
|---|---|
| in silver | one row, with the same `_record_hash` as the real one: proof that the replay is faithful |
| lost to a newer version | `rows_deduplicated: 1`, and the winner |
| `drop` rule | `not_null:customer_id`, although the real run wrote the reason nowhere |
| `quarantine` rule | `range:grand_total`, as in the quarantine |
| `filters` | `rows_filtered: 1`; to name the filter, run with one at a time |
| not in bronze | not loaded: created or deleted around the run, or left out by the bronze `query` |

The whole table is replayed, not only the rows of the key: a `unique` rule needs the rows that share the
value, and equality with the existing silver table is the proof that the job is still the same. Limits: a key
that a cast could not convert must be searched by its bronze value; without `audit.keep_lineage` there is no bronze run; and
two identical rows cannot be told apart. In a `merge` table, each row's `_silver_processed_at` leads
to its own record, and so to the job as it was then.

**What history is lost.** Bronze, silver and quarantine are replaced by each nightly run, so rows
can be traced for the **latest** run only. Run records say that last week's run rejected five
rows, not which five. If silver fails after bronze succeeded, silver still names the previous
bronze run, whose rows are gone; the tool must say so. Changes between two runs, and rows deleted
in the source, leave no trace in batch. On AWS the bucket keeps replaced files for 30 days
(quarantine: 7), and `files` in the run record names them, so they can be restored by hand. On kind they are
gone. To keep history on purpose, put the date in the bronze and silver paths; that needs no contract
change, but the storage grows by a full copy per day.

### CDC tables

There is no silver job, so the mapping is simple: every source column keeps its name, and `_cdc_op`,
`_cdc_position` and `_cdc_source_ts` come from the change event.

- **Columns** come from the schema of the Delta table and the topic in the applier's job. A
  result line cannot be used: a continuous applier prints one only when it stops.
- **Rows** carry `_cdc_position`, the exact place in the source's log. With `changelog` on, the original event and every
  earlier one are found: by the key, the position and the time of the batch, which the applier writes on both. In the
  chart's jobs only `orders` has it. The others have no partition and offset, because the row does not carry them.
- **Hard deletes** remove the row. The change log still knows it, and so do the older versions of the Delta table until
  vacuum: the version that removed the row says when, and whether the applier did it.
- **Names must match.** `_source` holds the topic prefix for CDC and the host for batch. The tool
  takes the host from the connector that fills the topic, or `sales.orders` would appear as two sources.

## The tool that shows it

Checked on the released packages and the projects' own repositories; none was run.

| | DataHub | OpenMetadata | Marquez |
|---|---|---|---|
| Takes events over HTTP | yes | yes, since documented for 2.1 (GAPS.md says only Kafka or Kinesis) | yes |
| Columns of files in S3 | yes | the connector's code: **tables only, not files** | yes |
| Reads `dataset` (which rows stay) | no, only `fields` | no, only `fields` | no, only `fields` |
| Metabase | tables. Columns are documented only for questions saved as models; the code also tries normal questions | tables to charts and dashboards, no columns | nothing |
| Memory | 8 GB tested by the project | at least 6 GB | light, but the last release is from October 2024 |

**No tool yet: the command line and the portal show it.** The dashboards on gold are files in Git, so the
lineage tool follows a number on a card to the source without a server. A catalog adds search and a graph, and the
questions that people make in Metabase itself, which no file holds.

**DataHub is the first to try**, because our lake is files and it has the best Metabase reader.
Two things to know: lineage is added and never removed unless
`DATAHUB_OPENLINEAGE_USE_PATCH=false`, and the Metabase and lake names of one table must be
made equal (it has a setting that maps Athena to Glue). `fields`-only readers lose the
filters; the command line still shows them.

**Airflow's OpenLineage provider stays off.** It is in the image and was tried with Airflow 2.11.0:
for a `KubernetesPodOperator` it sends the task's name and state, and **no datasets at all**. With
`inlets` and `outlets` it sends tables. The code of the newest releases has nothing for this operator either (read, not run).

## Rejected alternatives

| Alternative | Why not |
|---|---|
| one stored edge per row | as many edges as rows, every night, to say what the key already says |
| a `_run_id` column | [merged tables would break, and the rows already name their run](#why-no-run-column-on-the-rows) |
| each engine sends OpenLineage events | three clients in three languages, and network access and a token in every pod |
| Spark's own OpenLineage listener | covers one engine of three, and describes the engine's internal steps |
| an Airflow plugin that reads the pod's log | lineage would depend on the orchestrator, and miss jobs run without it |
| writing lineage by hand in the YAML | nobody keeps it true |

## Steps

Each step is useful even if the next never comes. The tool for columns was built first, because it
needs no contract change.

| # | Step | Useful for | Still wrong or missing after it |
|---|---|---|---|
| 1 (done) | silver spec: `run_id`, `processed_at`, `columns`; three engines and the suite | the log names the run and the columns | lost with the log |
| 2 (done) | bronze spec: `run_id`, `ingested_at`, `columns`; three engines | the same for bronze | the same |
| 3 (done) | `run_log` in both specs, the `_runs` prefix with write access in Terraform and [RUNTIME_CONTRACT.md](../../k8s/RUNTIME_CONTRACT.md), used in `lake_daily` | history of every run, also for freshness and row counts | records, but no answers; runs that end with an error leave no record |
| 4 (done) | lineage tool: trace a column | silver column to source column, for batch; prints OpenLineage events | no rows, no CDC |
| 5 (done) | lineage tool: trace a row, explain a missing one | support questions, trust | only the latest run; needs read access to bronze, so to personal data |
| 6 (done) | CDC in the tool: columns, and the last change of a row | all of silver | without a change log no offset, and no history older than vacuum |
| 7 | send the events to a catalog on kind, as a trial | search and a graph in the browser | – |
| 8 (done) | SQL lineage for gold, and for the cards of the dashboards; what uses a column | the whole path, dashboard to source and back | questions made in Metabase itself; rows cannot be followed through aggregates |

## Cost

| | Laptop | AWS |
|---|---|---|
| Steps 1 to 6 | nothing that keeps running; a few KB per run | the same, plus cents for S3 |
| Step 7 | about 8 GB of memory next to kind: too much for many laptops, so off by default | about one more `t3.large` node (8 GB) in `aws-dev`, roughly 60 USD a month, plus disks. This is an estimate, not a checked price |

## Hard to reverse

- **Dataset names.** A catalog stores descriptions and owners under them. The records do not hold
  them, so events can be made again with other names, but what people wrote in the catalog is lost.
- **The keys of the result line**, once other tools read them. Hence few keys.
- **What was not recorded.** Runs before step 3 have no lineage, ever.

Easy to reverse: the catalog, the tool, and the place of the records.

## What was not verified

- `openlineage.io`, `docs.datahub.com`, `docs.open-metadata.org` and `airflow.apache.org` are refused
  from the machine where this was written. The same documents were read in the projects' GitHub
  repositories, which can be ahead of a release.
- No catalog was started, so how it draws these events, and its Metabase reader against our
  Metabase version, are untested. OpenMetadata names only much older Metabase versions as tested.
- The prototype checked column names against the golden files, not the `source` of each.

The rest of this document is the reference for whoever builds it.

## The contract change

Both job specs get the same small addition. It is additive and optional: a job file that is valid
today stays valid, and no output table gets a new column.

### Result line: which run, and which columns

| Key | Bronze | Silver | Meaning |
|---|---|---|---|
| `run_id` | yes | yes | the UUID that is already in the file names (`part-00000-<uuid>.parquet`) |
| `ingested_at` | yes | | the exact `_ingested_at` of this run, as `YYYY-MM-DDTHH:MM:SS.ffffffZ`; `null` without metadata columns |
| `processed_at` | | yes | the exact `_silver_processed_at` of this run, same format; `null` when it is off |
| `columns` | `name`, `type` | `name`, `type`, `source` | every output column in order, hive partition columns included |

`source` is the **bronze** name of the column, and `null` for `_silver_processed_at` and
`_record_hash`. `type` uses the names of the silver spec (`string`, `int`, `bigint`, `double`,
`decimal(p,s)`, `boolean`, `date`, `timestamp`), plus `tinyint`, `smallint`, `float`, `binary`,
the unsigned `utinyint`, `usmallint`, `uint`, `ubigint`, and `other`.

```json
{"status": "ok", "layer": "silver", "run_id": "fd8a2456-081b-4a07-bba8-c1e0c9e126e8",
 "processed_at": "2026-12-22T00:52:06.288285Z",
 "columns": [{"name": "order_id", "type": "bigint", "source": "NumPedido"},
             {"name": "_silver_processed_at", "type": "timestamp", "source": null}]}
```

All keys are on `ok` lines; silver puts `run_id` on `failed` and `error` lines too, with
`started_at` and `finished_at`.

### Job file: where to keep the result

One optional block, the same in both specs:

```yaml
run_log:
  path: s3://lake/_runs/silver/commerce/orders/20261221T021700   # uses target.s3
```

When it is set, the job writes `<path>/<run_id>.json` with `{"job": <the job>, "result": <the
result line without `files`>}` after the target is written. Silver also writes it for a run that a quality gate
stopped (`failed`). A run that ends with an error leaves none in either layer, because the error text of
a database or an engine can quote a row. For the same reason the
record leaves out `files`: the folder of a hive partition holds a value of a row. The path must be on
the same kind of storage as `target.path`, whose settings it uses, and outside it, where `overwrite`
would delete the records. If only this write
fails, the job warns on stderr and still succeeds, because the data is already in place. The job
holds no passwords, by the rules of both specs. The pipeline puts Airflow's `{{ ts_nodash }}` in the path,
which ties the record to the DAG run without a new key. Older images refuse a job with an unknown
key (exit 2), so the new images must be deployed before a pipeline uses `run_log`.

**Why this is not the block that stores silver quality results.** `quality.results` is a table with one
row per rule, and a retry of a task replaces its file. Lineage needs the job, the whole result
line, and one record per attempt that later runs do not overwrite. Its `run_id` is the DAG
run of Airflow, not the UUID of the job; the record holds both, inside `job` and `result`.

### Why no run column on the rows

A `_run_id` column looks simpler and is worse. `merge` refuses an existing table with other
columns, so every merged table would have to be rebuilt; and the rows already carry the run:
`_ingested_at` plus `_source` name the bronze run, and `_silver_processed_at` names the silver run.
The result line only has to say which run wrote which value.

### How it is proved

| Where | Check |
|---|---|
| silver, all three engines | `processors/silver_conformance`: `columns` joins the golden files and is also compared with the Parquet schema; `run_id` must be the UUID in the file names; `processed_at` must be a value found in the rows. Then `run_id` and `processed_at` are removed before the comparison, as `started_at` is today |
| new conformance cases | one with `rename`, `snake_case`, `exclude` and a hive partition, for `source`; one with `run_log`, for a good and a failed run |
| bronze, all three engines | **the conformance suite does not cover bronze.** Each engine's own unit test checks the keys, and its integration test compares `columns` with the file it wrote, for a `table` and for a `query` |

Spark bronze already prints `run_id`, and Rust bronze already stores it inside the Parquet file; the
change makes that a rule.

## The event format

One [OpenLineage](https://github.com/OpenLineage/OpenLineage) `RunEvent` with `eventType: COMPLETE`
per successful run, made from the run record. Of the three event types, it is the one that DataHub,
OpenMetadata and Marquez all take.

| Field | Value |
|---|---|
| `run.runId` | `run_id`; without it, the UUID in the names of the `files` |
| `job.namespace`, `job.name` | `data-stack`, `silver.commerce.orders`: layer and folders of the target, so it does not depend on the orchestrator |
| PostgreSQL dataset | namespace `postgres://<host>:<port>`, name `<database>.<schema>.<table>` |
| MySQL dataset | namespace `mysql://<host>:<port>`, name `<database>.<table>` |
| lake dataset | namespace `s3://<bucket>`, name `silver/commerce/orders` (the folder, no slash at the end, no file) |
| output facets | `schema` from `columns`, and `columnLineage` 1-2-0 |

How a job becomes column lineage:

| In the job | In `columnLineage` |
|---|---|
| kept or renamed only | `fields`, `DIRECT` / `IDENTITY` |
| `cast`, `trim`, `lowercase`, `uppercase`, `null_values`, `empty_to_null`, `defaults` | `fields`, `DIRECT` / `TRANSFORMATION`, with the steps in `description` |
| `record_hash` | `fields`, `DIRECT` / `TRANSFORMATION` from every hashed column, `masking: true` |
| `source.where`, `filters`, rules with `drop` or `quarantine`, `on_cast_error` with the same | `dataset`, `INDIRECT` / `FILTER` |
| `deduplicate` keys and order | `dataset`, `INDIRECT` / `WINDOW` |
| rules with `warn` or `fail` | nothing: they change no row |
| gold `query`: a value, an aggregate | `fields`, `DIRECT` / `IDENTITY`, `TRANSFORMATION`, `AGGREGATION` |
| gold `query`: the condition of a `CASE` or `FILTER`, the order in a window or an aggregate | `fields`, `INDIRECT` / `CONDITIONAL`, `WINDOW`, `SORT` |
| gold `query`: `WHERE`, `JOIN`, `GROUP BY`, `ORDER BY` with a limit | `dataset`, `INDIRECT` / `FILTER`, `JOIN`, `GROUP_BY`, `SORT` |

A job that was not run has no `runId`. For it the tool prints a `JobEvent`, which not every catalog
takes. What the tool cannot prove is absent from `columnLineage` and listed in a facet of our own,
`dataStack_lineageGaps`, with the reason.

`dataset` holds what decides which rows stay, once for the table. The older form repeats it on
every column, and the OpenLineage documentation advises against it.

Sources:
[facet schema](https://github.com/OpenLineage/OpenLineage/blob/main/spec/facets/ColumnLineageDatasetFacet.json),
[facet guide](https://github.com/OpenLineage/OpenLineage/blob/main/website/docs/spec/facets/dataset-facets/column_lineage_facet.md),
[dataset names](https://github.com/OpenLineage/OpenLineage/blob/main/website/docs/spec/naming.md),
[DataHub and OpenLineage](https://github.com/datahub-project/datahub/blob/master/docs/lineage/openlineage.md),
[DataHub and Metabase](https://github.com/datahub-project/datahub/blob/master/metadata-ingestion/docs/sources/metabase/metabase_post.md),
[OpenMetadata and OpenLineage](https://github.com/open-metadata/docs-om/blob/main/v2.1.x/how-to-guides/data-lineage/openlineage.mdx),
[Marquez changelog](https://github.com/MarquezProject/marquez/blob/main/CHANGELOG.md).
