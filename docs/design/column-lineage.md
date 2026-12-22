# Lineage design: columns and rows

**Status: a proposal, nothing here is built.** The contract and the event format below are what an
implementation follows. The choice of the tool that shows lineage is the owner's.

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

`run_id` is on every silver line except `invalid`; `ingested_at`, `processed_at` and `columns`
are on `ok` lines.

### Job file: where to keep the result

One optional block, the same in both specs:

```yaml
run_log:
  path: s3://lake/_runs/silver/commerce/orders/20261221T021700   # uses target.s3
```

When it is set, the job writes `<path>/<run_id>.json` with `{"job": <the job>, "result": <the
result line>}` after the target is written, and also when the run fails. If only this write fails, the job
warns on stderr and still succeeds, because the data is already in place. The job holds no
passwords, by the rules of both specs. The pipeline puts Airflow's `{{ ts_nodash }}` in the path,
which ties the record to the DAG run without a new key.

**If the task that stores silver quality results (O17) settles on another block name or place,
lineage uses that one**, and bronze gets the same block. Two mechanisms for one result line would
be a mistake. Lineage needs only three things from it: the whole result line, the job, and one
record per run that later runs do not overwrite.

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
| `run.runId` | `run_id` |
| `job.namespace`, `job.name` | `data-stack`, `<dag_id>.<task_id>` (the same form as Airflow's provider) |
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

`dataset` holds what decides which rows stay, once for the table. The older form repeats it on
every column, and the OpenLineage documentation advises against it.
