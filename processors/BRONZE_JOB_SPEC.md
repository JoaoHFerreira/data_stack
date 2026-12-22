# Bronze job spec (v1)

Every bronze processor (`processors/<engine>/bronze/`) does the same thing: read a table
or a query from a relational database and write it as Parquet into the lake. The engine
changes; the job file, the CLI and the result do not. Airflow only starts the container
(`kubernetes_pod` in the DAG factory) and passes the job.

## CLI

```
<entrypoint> --job /path/to/job.yaml      # YAML or JSON file
<entrypoint> --job-json '{"version": 1, ...}'
```

Exactly one of `--job` / `--job-json`. Exit codes:

| code | meaning |
|------|---------|
| 0 | success |
| 1 | runtime failure (connection, query, write) |
| 2 | invalid job (unknown key, missing field, bad value), detected before any I/O |

Logs go to stderr. On success the **last line of stdout** is a single JSON object:

```json
{"status": "ok", "engine": "duckdb", "layer": "bronze", "rows": 891,
 "target": "s3://lake/bronze/commerce/orders", "files": ["part-00000-<uuid>.parquet"],
 "started_at": "2025-08-30T22:17:32Z", "finished_at": "2025-08-30T22:17:35Z",
 "run_id": "<uuid>", "ingested_at": "2025-08-30T22:17:32.123456Z",
 "columns": [{"name": "order_id", "type": "bigint"}, {"name": "_source", "type": "string"}]}
```

| Key | Meaning |
|---|---|
| `files` | paths relative to `target.path` |
| `run_id` | the uuid in the file names of this run |
| `ingested_at` | the exact `_ingested_at` of this run, `YYYY-MM-DDTHH:MM:SS.ffffffZ`; `null` without metadata columns |
| `columns` | every output column in order, partition columns included, with the type the engine wrote |

Type names: `tinyint`, `smallint`, `int`, `bigint`, `utinyint`, `usmallint`, `uint`, `ubigint`,
`float`, `double`, `decimal(p,s)`, `boolean`, `string`, `binary`, `date`, `timestamp` (with or
without time zone) and `other`. A partition column is not inside the files, so a reader may give it
another type than the one listed.

## Job file

```yaml
version: 1                      # required, must be 1

source:
  type: postgres                # required: postgres | mysql
  host: db.internal             # required
  port: 5432                    # optional, default 5432 (postgres) / 3306 (mysql)
  database: app                 # required
  user: reader                  # required
  password_env: SOURCE_DB_PASSWORD   # optional: NAME of the env var holding the password
  # exactly one of table / query
  table: public.orders          # [schema.]table
  query: SELECT * FROM public.orders WHERE updated_at >= '2025-01-01'
  fetch_size: 10000             # optional hint: rows per batch

target:
  path: s3://lake/bronze/sales/orders   # required: local path, file:// URI or s3://bucket/prefix
  mode: overwrite               # optional: overwrite (default) | append | error_if_exists
  compression: snappy           # optional: snappy (default) | zstd | gzip | none
  partition_by: []              # optional: hive-style col=value directories
  add_metadata_columns: true    # optional, default true: adds _ingested_at and _source
  s3:                           # optional, only read for s3:// paths
    endpoint_url: http://minio:9000   # optional: MinIO, LocalStack, moto
    region: us-east-1           # optional, default us-east-1
    allow_http: false           # optional, default false; true for a plain-http endpoint

run_log:                        # optional: keep a record of each run ("Run log")
  path: s3://lake/_runs/bronze/sales/orders/20250830T221700   # required; uses target.s3

engine_options:                 # optional: tuning that only one engine understands
  spark:                        # each engine reads its own entry and ignores the others
    partition_column: id        # e.g. parallel JDBC read
    num_partitions: 8
  duckdb: {}
  rust: {}
```

Unknown keys anywhere are an error (exit 2), so typos never pass silently. The only
exception is `engine_options`: an engine validates its own entry strictly and ignores the
entries of other engines, so one job file can carry tuning for several engines. Each
engine's README lists the options it accepts.

### Credentials

Never in the job file. The database password comes from the env var named by
`source.password_env`. S3 uses the standard `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY` and optional `AWS_SESSION_TOKEN`. In Airflow these env vars come
from Kubernetes secrets.

### S3 settings from the environment

For an `s3://` target, each `target.s3` key the job leaves out (or the whole block) falls
back to the standard AWS variables, and a key set in the job always wins:

| Key | Fallback, in order | Default |
|---|---|---|
| `endpoint_url` | `AWS_ENDPOINT_URL_S3`, then `AWS_ENDPOINT_URL` | AWS S3 |
| `region` | `AWS_REGION`, then `AWS_DEFAULT_REGION` | `us-east-1` |
| `allow_http` | `AWS_ALLOW_HTTP` (`true` / `false`) | `false` |

Empty variables count as unset. An endpoint taken from the environment is validated like
a job value (a plain-http one needs `allow_http` or `AWS_ALLOW_HTTP=true`, exit 2).
Local targets ignore these variables. Credentials still come from the standard AWS chain.

## Run log

The result line is lost with the task log. With `run_log`, a successful run also writes
`<run_log.path>/<run_id>.json`:

```json
{"job": {"version": 1, "...": "..."}, "result": {"status": "ok", "run_id": "<uuid>", "...": "..."}}
```

- `job` is the job as it was given. It holds no password, because the job file never does.
- `result` is the result line without `files`: the folder of a hive partition holds a value of a
  row, and records are kept longer than data. For the same reason a failed run writes no record: the
  error text of a database can quote a row.
- It is written after the target is in place. If only this write fails, the engine logs a warning
  and the run still succeeds.
- `run_log.path` follows the rules of `target.path`, is on the same kind of storage (S3 or local),
  and is outside `target.path`, where `overwrite` would delete it. Otherwise: exit 2.
- Each run has its own file and nothing deletes them. A pipeline puts Airflow's `{{ ts_nodash }}` in
  the path to say which DAG run a record belongs to.
- An image built before this block existed refuses it as an unknown key (exit 2): deploy the images
  first, then use it in a pipeline.

What the records are for: [lineage/](../lineage/README.md).

## Semantics

- **overwrite**: after a successful write, `target.path` holds only this run's files. A
  failed run must not leave a half-replaced dataset when it can be avoided (write to a
  temporary prefix, then swap; or delete old files only after the new ones are written).
- **append**: add new files with unique names; never touch existing files.
- **error_if_exists**: fail (exit 1) if `target.path` already holds any file.
- **File names**: `part-<5-digit index>-<run uuid>.parquet`. Engine marker files such as
  Spark's `_SUCCESS` are allowed; readers ignore files starting with `_` or `.`.
- **Metadata columns** (when `add_metadata_columns`):
  - `_ingested_at`: timestamp (UTC, microseconds), the same value for every row of a run;
  - `_source`: string, `<type>://<host>:<port>/<database>/<table>`, or `.../query` for a query.
- **Types**: keep the source types as closely as Parquet allows: integers keep their width,
  `numeric/decimal(p,s)` stays decimal, dates stay dates, timestamps are microsecond
  timestamps (`timestamptz` normalised to UTC), booleans stay booleans (MySQL
  `tinyint(1)` may become boolean or int8, documented per engine), JSON and other types
  become strings. Each engine's README lists any deviation.
- **Empty result**: not an error. Write one Parquet file with the schema and 0 rows when
  the engine can; otherwise write nothing and report `"rows": 0`.
- **Column names** are kept as the source gives them. Renaming is a silver concern.

## Image

Each processor has a `Dockerfile` whose `ENTRYPOINT` is the CLI above, built as
`<engine>-bronze:latest` (e.g. `duckdb-bronze:latest`).

## Airflow example

```yaml
- task_id: extract_orders
  operator: kubernetes_pod
  image: duckdb-bronze:latest
  arguments: ["--job-json", '{"version": 1, "source": {...}, "target": {...}}']
  secrets:
    - {secret: sales-db, key: password, env: SOURCE_DB_PASSWORD}
    - {secret: lake-s3, key: access_key_id, env: AWS_ACCESS_KEY_ID}
    - {secret: lake-s3, key: secret_access_key, env: AWS_SECRET_ACCESS_KEY}
```
