# rust-bronze

A small, fast, low-memory **bronze-layer processor** written in Rust. It reads one table or
query from **PostgreSQL** or **MySQL** and writes it as **Parquet** to a local directory
or **S3** (AWS, MinIO, moto), implementing the shared contract
[`processors/BRONZE_JOB_SPEC.md`](../../BRONZE_JOB_SPEC.md) (v1). The same job file runs
unchanged on the DuckDB and Spark bronze processors.

- One 20 MB binary in a 66 MB distroless image, non-root.
- Streams: memory is bounded by a few record batches and one row group, whatever the table size.
- Native drivers: PostgreSQL binary `COPY` (or a server-side portal), MySQL binary protocol.
- Arrow-rs 60 / parquet-rs 60 / object_store 0.14, all in one Arrow release train.
- Safe writes: staging prefix, then commit; `overwrite` never leaves a half-replaced dataset.

## Contents

1. [Where it fits](#where-it-fits)
2. [Rust, DuckDB or Spark?](#rust-duckdb-or-spark)
3. [Quickstart](#quickstart)
4. [Job file](#job-file) and [examples](#job-examples)
5. [CLI reference](#cli-reference)
6. [`engine_options.rust` reference](#engine_optionsrust-reference)
7. [Type mapping](#type-mapping)
8. [Write modes and safety](#write-modes-and-safety)
9. [S3 / MinIO configuration](#s3--minio-configuration)
10. [Performance and memory tuning](#performance-and-memory-tuning)
11. [Airflow](#airflow)
12. [Deployment requirements](#deployment-requirements)
13. [Development and testing](#development-and-testing)
14. [Troubleshooting](#troubleshooting)
15. [Deviations from the spec](#deviations-and-engine-specific-choices)

## Where it fits

Medallion architecture: **bronze** is the raw, typed copy of the source, **silver** cleans
and conforms, **gold** serves. Airflow only orchestrates: one YAML-driven DAG factory turns
each task into an operator, and a `kubernetes_pod` task starts this image with the job.
All compute happens in the pod.

```mermaid
flowchart LR
    subgraph Airflow["Airflow (orchestration only)"]
        Y["domains/&lt;domain&gt;/*.yaml"] --> F["DAG factory<br/>operator_factory.kubernetes_pod"]
    end
    F -- "starts pod: --job-json '{...}'<br/>secrets as env vars" --> P
    subgraph K8s["Kubernetes pod: rust-bronze"]
        P["CLI + validation<br/>(exit 2 on bad job)"] --> S["source task<br/>tokio-postgres / mysql_async"]
        S -- "Arrow RecordBatches<br/>(bounded channel)" --> W["Parquet writer<br/>rollover, partitions"]
        W --> ST["_staging-&lt;run&gt;/"] --> C["commit: move + overwrite cleanup"]
    end
    PG[(PostgreSQL)] --> S
    MY[(MySQL)] --> S
    C --> L[("lake: s3://… or /lake/…<br/>bronze/&lt;domain&gt;/&lt;table&gt;/part-NNNNN-&lt;uuid&gt;.parquet")]
    L --> SV["silver processors"]
```

## Rust, DuckDB or Spark?

All three read the same job and write the same layout; pick per table.

| | **rust-bronze** | duckdb-bronze | spark-bronze |
|---|---|---|---|
| Best for | any size on a single pod; tight memory; many small/medium tables; fast cold start | small/medium tables, quick SQL-friendly extracts | very large tables that need a **parallel** read (`partition_column`, `num_partitions`) |
| Read path | one connection, streamed (binary COPY / binary protocol) | DuckDB postgres/mysql scanners | JDBC, optionally parallel |
| Memory | ~ batch + row group (tens to a few hundred MB) | depends on DuckDB buffering | JVM, executors |
| Image / start | 66 MB, starts in milliseconds | Python + DuckDB | JVM + Spark |
| Avoid when | you need parallel reads of one huge table from replicas | very large tables | small tables (overhead) |

Rule of thumb: start with Rust or DuckDB; move a table to Spark only when one connection
cannot read it fast enough.

## Quickstart

```bash
cd processors/rust/bronze
make image                                   # -> rust-bronze:dev  (IMAGE_TAG=latest for :latest)

# a table from Postgres to a local directory
mkdir -p /tmp/lake && chmod 777 /tmp/lake
docker run --rm --network host -v /tmp/lake:/lake -e SOURCE_DB_PASSWORD=test rust-bronze:dev \
  --job-json '{"version": 1,
    "source": {"type": "postgres", "host": "localhost", "database": "app", "user": "test",
               "password_env": "SOURCE_DB_PASSWORD", "table": "public.orders"},
    "target": {"path": "/lake/bronze/app/orders"}}'

# the same to S3 (MinIO / moto on localhost:9000)
docker run --rm --network host -e SOURCE_DB_PASSWORD=test \
  -e AWS_ACCESS_KEY_ID=minio -e AWS_SECRET_ACCESS_KEY=minio123 rust-bronze:dev \
  --job-json '{"version": 1,
    "source": {"type": "postgres", "host": "localhost", "database": "app", "user": "test",
               "password_env": "SOURCE_DB_PASSWORD", "table": "public.orders"},
    "target": {"path": "s3://lake/bronze/app/orders",
               "s3": {"endpoint_url": "http://localhost:9000", "allow_http": true}}}'
```

Last stdout line:

```json
{"status":"ok","engine":"rust","layer":"bronze","rows":100000,"target":"/lake/bronze/app/orders","files":["part-00000-4a4e53f4-7e54-455c-a573-af3accfd31af.parquet"],"started_at":"2026-12-20T15:43:34Z","finished_at":"2026-12-20T15:43:35Z","run_id":"4a4e53f4-7e54-455c-a573-af3accfd31af","ingested_at":"2026-12-20T15:43:34.871092Z","columns":[{"name":"id","type":"bigint"},{"name":"status","type":"string"},{"name":"_ingested_at","type":"timestamp"},{"name":"_source","type":"string"}]}
```

Without Docker: `cargo run --release -- --job examples/local_minio.yaml`.

## Job file

The full schema is in the [spec](../../BRONZE_JOB_SPEC.md). Summary:

| key | required | default | notes |
|-----|----------|---------|-------|
| `version` | yes | | must be `1` |
| `source.type` | yes | | `postgres` \| `mysql` |
| `source.host`, `database`, `user` | yes | | |
| `source.port` | | 5432 / 3306 | |
| `source.password_env` | | none | NAME of the env var with the password; unset var = exit 2 |
| `source.table` / `source.query` | exactly one | | `[schema.]table` (each part matched exactly, quoted) or any SELECT; trailing `;` removed |
| `source.fetch_size` | | 10000 | rows per batch (overridden by `engine_options.rust.batch_size`) |
| `target.path` | yes | | local path, `file:///abs/path`, `s3://bucket/prefix` (a prefix is required) |
| `target.mode` | | `overwrite` | `overwrite` \| `append` \| `error_if_exists` |
| `target.compression` | | `snappy` | `snappy` \| `zstd` \| `gzip` \| `none` |
| `target.partition_by` | | `[]` | hive `col=value/` directories |
| `target.add_metadata_columns` | | `true` | `_ingested_at` (timestamp[us, UTC], run start) and `_source` |
| `target.s3.endpoint_url`, `region`, `allow_http` | | env / us-east-1 / false | only for `s3://` |
| `run_log.path` | | none | folder of the run records, one file per run ("Run log" in the spec) |
| `engine_options.rust` | | | see below; `spark`, `duckdb`, … entries are ignored |

Unknown keys anywhere (including inside `engine_options.rust`) are an error with the key
path in the message, e.g. `invalid job: source: unknown field 'tabel', expected one of …`.
Explicit `null` means "default".

### Job examples

PostgreSQL table to S3, partitioned, TLS verified ([examples/postgres_orders.yaml](examples/postgres_orders.yaml)):

```yaml
version: 1
source:
  type: postgres
  host: sales-db.internal
  database: sales
  user: bronze_reader
  password_env: SOURCE_DB_PASSWORD
  table: public.orders
  fetch_size: 20000
target:
  path: s3://lake/bronze/sales/orders
  mode: overwrite
  compression: zstd
  partition_by: [order_date]
engine_options:
  rust:
    max_bytes_per_file: 268435456
    s3_concurrency: 8
    tls: verify-full
    tls_ca_file: /etc/db-ca/ca.pem
  spark: {partition_column: id, num_partitions: 8}   # ignored here, used by spark-bronze
```

MySQL query appended to a local directory / PVC ([examples/mysql_customers_query.yaml](examples/mysql_customers_query.yaml)):

```yaml
version: 1
source:
  type: mysql
  host: crm-db.internal
  database: crm
  user: bronze_reader
  password_env: SOURCE_DB_PASSWORD
  query: >
    SELECT id, name, email, vip, created_at, balance
    FROM customers WHERE updated_at >= NOW() - INTERVAL 1 DAY
target:
  path: /lake/bronze/crm/customers_daily
  mode: append
```

## CLI reference

```
rust-bronze --job <PATH>          # YAML file (JSON if the name ends in .json)
rust-bronze --job-json '<JSON>'   # inline JSON
rust-bronze --help | --version
```

| exit | meaning |
|------|---------|
| 0 | success; the last stdout line is the result JSON (`files` relative to `target.path`) |
| 1 | runtime failure: connection, query, decode, write, commit, SIGTERM/SIGINT |
| 2 | invalid job or usage (unknown key, wrong type, missing field, bad value, missing password env var, unreadable job file), before any source/target I/O |

Nothing is printed on stdout on failure. Logs go to **stderr**.

| env var | effect |
|---------|--------|
| `RUST_LOG` | log filter, default `info` (`debug` shows the SQL and each file) |
| `LOG_FORMAT=json` | JSON log lines (for log shippers) |
| the one named by `password_env` | database password |
| `AWS_*` | S3 credentials, region, endpoint (see S3 section) |

## `engine_options.rust` reference

All optional. Validated strictly (unknown key or bad value = exit 2). Sizes are bytes.

| option | default | applies to | effect |
|--------|---------|-----------|--------|
| `batch_size` | `source.fetch_size` or 10000 | read | rows per Arrow batch (and per round trip with `postgres_protocol: cursor`) |
| `batch_max_bytes` | 67108864 (64 MiB) | read | a batch is cut early when its raw values reach this size (wide rows) |
| `prefetch_batches` | 2 | read | batches decoded ahead of the writer (pipelining depth, max 64) |
| `connect_timeout_secs` | 30 | read | TCP + handshake timeout |
| `tls` | `disable` | read | `disable` \| `require` (encrypted, certificate not verified) \| `verify-full` (CA chain + host name) |
| `tls_ca_file` | system roots (PG) / Mozilla roots (MySQL) | read | PEM CA bundle; only with `verify-full` |
| `postgres_protocol` | `copy` | postgres | `copy`: `COPY (q) TO STDOUT (FORMAT binary)`, fastest; `cursor`: portal fetched `batch_size` rows at a time (for PG-compatible systems without COPY) |
| `unconstrained_numeric_scale` | unset | postgres | unset: plain `numeric` (no precision) becomes an exact string; `0..38`: `decimal(38, s)` (rounded half away from zero; overflow = exit 1) |
| `tinyint1_as_boolean` | `true` | mysql | `TINYINT(1)` as boolean (non-zero = true) or int8 |
| `mysql_net_write_timeout_secs` | 3600 | mysql | session `net_write_timeout`/`net_read_timeout`, so the server does not drop a slow reader |
| `row_group_size` | 131072 | write | max rows per row group |
| `row_group_max_bytes` | 134217728 (128 MiB) | write | a row group is closed when its encoded size reaches this |
| `max_rows_per_file` | unlimited | write | exact row cap per file, then a new file starts |
| `max_bytes_per_file` | 536870912 (512 MiB) | write | approximate size cap per file (max 4 GiB on S3) |
| `compression_level` | zstd 1, gzip 6 | write | zstd 1–22, gzip 0–9; error with snappy/none |
| `max_open_files` | 32 | partitioned | partition files open at once; the least recently used is closed (a later row for it starts a new file) |
| `max_buffered_bytes` | 536870912 (512 MiB) | partitioned | when open files buffer more than this in total, the largest row groups are flushed |
| `keep_partition_columns` | `false` | partitioned | also keep partition columns inside the files (default: only in the path, like Spark/DuckDB) |
| `s3_part_size` | 10485760 (10 MiB) | S3 | multipart part size (min 5 MiB) |
| `s3_concurrency` | 4 | S3 | parts uploaded in parallel per file (max 64) |
| `s3_virtual_hosted_style` | `false` | S3 | `https://bucket.endpoint/key` instead of path style |

Options of the other database type are rejected (e.g. `tinyint1_as_boolean` on a Postgres job).

## Type mapping

Every field is nullable. Each Parquet field carries its source type in the Arrow field
metadata key `source_type` (`jsonb`, `numeric(12,2)`, `tinyint(1)`, …), so silver knows
which strings hold JSON.

### PostgreSQL

| PostgreSQL | Arrow / Parquet |
|------------|-----------------|
| `smallint`, `integer`, `bigint` | int16, int32, int64 |
| `oid` | uint32 |
| `real`, `double precision` | float32, float64 |
| `numeric(p,s)` p ≤ 38 | decimal128(p,s) |
| `numeric(p,s)` 38 < p ≤ 76 | decimal256(p,s) |
| `numeric(p,s)` negative scale / scale > p (PG 15+) | decimal(p−s, 0) / decimal(s, s) |
| `numeric` (unconstrained) | string, exact text (or decimal(38,s), see `unconstrained_numeric_scale`) |
| `numeric` `NaN`/`±Infinity` in a decimal column | NULL (counted in a warning) |
| `boolean` | bool |
| `date` | date32 (`±infinity` → NULL, warning) |
| `timestamp` | timestamp[us] (`±infinity` → NULL) |
| `timestamptz` | timestamp[us, tz=UTC] |
| `time` | time64[us] |
| `timetz` | string `12:34:56.5+05:30` |
| `interval` | string, ISO 8601 (`P1Y2M3DT4H5M6.5S`) |
| `text`, `varchar`, `char(n)` (padded), `name`, `citext`, enums | string |
| `json`, `jsonb`, `xml` | string (JSON text) |
| `uuid` | string (hyphenated) |
| `inet`, `cidr`, `macaddr`, `macaddr8`, `"char"` | string |
| `bytea` | binary |
| domains | as their base type |
| arrays, ranges, composites, `money`, `bit`, geometric, `tsvector`, … | string, the server's text output (the query is wrapped with `::text`) |

### MySQL

| MySQL | Arrow / Parquet |
|-------|-----------------|
| `TINYINT(1)` / `BOOL` | bool (or int8 with `tinyint1_as_boolean: false`) |
| `TINYINT`, `SMALLINT`, `MEDIUMINT`, `INT`, `BIGINT` | int8, int16, int32, int32, int64 |
| … `UNSIGNED` | uint8, uint16, uint32, uint32, uint64 |
| `YEAR` | int16 |
| `FLOAT`, `DOUBLE` | float32, float64 |
| `DECIMAL(p,s)` p ≤ 38 / ≤ 65 | decimal128(p,s) / decimal256(p,s) |
| `DATE` | date32 (`0000-00-00` and other invalid dates → NULL, warning) |
| `DATETIME(n)` | timestamp[us] |
| `TIMESTAMP(n)` | timestamp[us, tz=UTC] (session time zone forced to UTC) |
| `TIME(n)` | string `[-]HHH:MM:SS[.fff]` (MySQL TIME spans ±838 h, which Parquet TIME cannot hold) |
| `CHAR`, `VARCHAR`, `TEXT`, `ENUM`, `SET`, `JSON` | string |
| `BINARY`, `VARBINARY`, `BLOB`, `GEOMETRY`, `VECTOR` | binary |
| `BIT(1)` / `BIT(n)` | bool / uint64 |

Spark reads uint64 as decimal(20,0) and older readers may not know unsigned types; cast
in the query (`CAST(x AS SIGNED)`) if a consumer needs signed integers.

## Write modes and safety

Every run has a UUID; its files are named `part-<5-digit index>-<run uuid>.parquet`
(index unique within the run, across partitions).

1. **Preflight**: one LIST of the target (checks access before the source is read).
   `error_if_exists` fails here (exit 1) if any object exists.
2. **Write**: all files go to `<target>/_staging-<run uuid>/…` (readers ignore `_` paths).
3. **Commit**: each staged file is moved to its final name (local: atomic rename; S3:
   server-side copy + delete). If a move fails, the already moved files are deleted again
   and the previous dataset is untouched.
4. **overwrite**: only after every new file is in place, every other object below the
   target (previous files, stale `_staging-*` of crashed runs) is deleted.
   **append**: nothing else is touched. **error_if_exists**: re-checked before the move.
5. Any failure before the commit (or SIGTERM/SIGINT) deletes the staging prefix; exit 1.

Empty result: one file with the schema and 0 rows (with `partition_by`, at the target root,
with the full schema). Concurrent runs against the same target are not supported.

## S3 / MinIO configuration

Credentials are resolved by object_store's `AmazonS3Builder::from_env()`, in this order:
static keys (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`), web
identity (`AWS_WEB_IDENTITY_TOKEN_FILE` + `AWS_ROLE_ARN`: **IRSA on EKS**, no static
keys), ECS/container credentials, then the EC2 instance metadata service.

| setting | source (first wins) |
|---------|---------------------|
| endpoint | `target.s3.endpoint_url`, then `AWS_ENDPOINT_URL_S3` / `AWS_ENDPOINT`, then AWS |
| region | `target.s3.region`, then `AWS_REGION` / `AWS_DEFAULT_REGION`, then `us-east-1` |
| plain http | `target.s3.allow_http`, then `AWS_ALLOW_HTTP`, then false |
| addressing | path style; `s3_virtual_hosted_style: true` for virtual-hosted |

MinIO: `endpoint_url: http://minio:9000`, `allow_http: true`, keys from env. HTTPS
proxies are honoured through `HTTPS_PROXY`/`NO_PROXY`. Add an S3 lifecycle rule
"abort incomplete multipart uploads after 1 day": a pod killed with SIGKILL can leave one.

## Performance and memory tuning

Memory ≈ `prefetch_batches + 1` batches (≈ `batch_size` × row width, capped by
`batch_max_bytes`) + one in-progress row group (≤ `row_group_max_bytes`, encoded) +
`s3_concurrency` × `s3_part_size` per open file. With defaults and normal rows this stays
well under 512 MiB; with `partition_by` the total buffered by open files is capped by
`max_buffered_bytes`.

- Reading and writing overlap: the source task decodes while the writer encodes/uploads.
- Throughput: raise `batch_size` (20k–100k) for narrow rows; lower it for very wide rows.
- Fewer, larger files: raise `max_bytes_per_file`; for S3 keep it ≤ 4 GiB.
- Faster uploads: raise `s3_concurrency` (each part buffers `s3_part_size`).
- CPU: snappy (default) is cheapest; zstd 1–3 gives smaller files for little CPU.
- Partitioning by a high-cardinality column creates many small files: keep `max_open_files`
  high enough, or sort the query by the partition columns (`ORDER BY day`) so each
  partition is written once.
- Postgres: `COPY` is the fastest path; `cursor` costs a round trip per batch.

## Airflow

A pipeline file in `airflow/dags/domains/<domain>/<pipeline>.yaml` (the DAG factory reads
it; see `airflow/dags/dag_factory/operator_factory.py`, builder `kubernetes_pod`):

```yaml
start_date: 2026-01-01
schedule: "0 3 * * *"
tasks:
  - task_id: bronze_orders
    operator: kubernetes_pod
    image: registry.example.com/data-stack/rust-bronze:1.0.0
    image_pull_policy: IfNotPresent
    arguments:
      - --job-json
      - >-
        {"version": 1,
         "source": {"type": "postgres", "host": "sales-db.internal", "database": "sales",
                    "user": "bronze_reader", "password_env": "SOURCE_DB_PASSWORD",
                    "table": "public.orders"},
         "target": {"path": "s3://lake/bronze/sales/orders", "compression": "zstd"},
         "engine_options": {"rust": {"tls": "verify-full"}}}
    secrets:
      - {secret: sales-db, key: password, env: SOURCE_DB_PASSWORD}
      # MinIO / static keys only; on EKS use IRSA (service_account_name) instead:
      - {secret: lake-s3, key: access_key_id, env: AWS_ACCESS_KEY_ID}
      - {secret: lake-s3, key: secret_access_key, env: AWS_SECRET_ACCESS_KEY}
    env_vars: {RUST_LOG: info, LOG_FORMAT: json}
    resources:
      requests: {cpu: 500m, memory: 256Mi}
      limits: {cpu: "2", memory: 1Gi}
    retries: 2
    retry_delay: 5m
    execution_timeout: 2h

  - task_id: silver_orders
    operator: kubernetes_pod
    image: registry.example.com/data-stack/spark-silver:1.0.0
    upstream: [bronze_orders]
    # ...
```

`overwrite` makes retries idempotent. The pod needs no volumes for S3 targets; for a local
lake mount a PVC (`volumes: [{name: lake, mount_path: /lake, pvc: lake}]`).

## Deployment requirements

| item | value |
|------|-------|
| Image | `<registry>/rust-bronze:<tag>` (`make image IMAGE_REGISTRY=… IMAGE_TAG=…`); Dockerfile is registry-agnostic |
| Entrypoint | `/usr/local/bin/rust-bronze` (args: `--job-json '…'` or `--job /path`) |
| User | non-root uid/gid 65532 (distroless `nonroot`); read-only root filesystem works (it writes only to the target) |
| Ports | none (no server, no probes needed; it is a batch pod that exits) |
| Network egress | the source database; S3 endpoint (443, or MinIO port); STS (`sts.<region>.amazonaws.com`) with IRSA |
| Exit codes | 0 ok, 1 runtime (retry makes sense), 2 invalid job (do not retry) |
| S3 settings from env | job `target.s3` keys win; unset ones come from `AmazonS3Builder::from_env` (`AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP`), as in the spec |

Environment variables:

| variable | required | notes |
|----------|----------|-------|
| `<password_env>` (e.g. `SOURCE_DB_PASSWORD`) | if the DB needs a password | from a Kubernetes Secret |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` | MinIO / static keys only | Secret; never in the cloud (use IRSA) |
| `AWS_ROLE_ARN`, `AWS_WEB_IDENTITY_TOKEN_FILE` | IRSA | injected by EKS for an annotated service account |
| `AWS_REGION`, `AWS_ENDPOINT_URL_S3`, `AWS_ALLOW_HTTP` | optional | job keys win |
| `RUST_LOG`, `LOG_FORMAT` | optional | `info` / text by default |
| `HTTPS_PROXY`, `NO_PROXY`, `SSL_CERT_FILE` | optional | corporate proxy / extra CA for S3 |

Secrets: the database password (one key), S3 keys only outside AWS, and optionally the
database CA bundle mounted as a file for `tls_ca_file` (`secrets: [{secret: db-ca, mount_path: /etc/db-ca}]`).

Resources (one pod per table; CPU = decode + encode, usually 1–2 cores busy):

| job size | requests | limits | suggested options |
|----------|----------|--------|-------------------|
| small (< 1 M rows) | cpu 250m, memory 128Mi | cpu 1, memory 512Mi | defaults |
| medium (1–100 M rows) | cpu 500m, memory 256Mi | cpu 2, memory 1Gi | `batch_size: 20000`, zstd |
| large (> 100 M rows or wide rows / many partitions) | cpu 1, memory 512Mi | cpu 2, memory 2Gi | `max_bytes_per_file: 1073741824`, `s3_concurrency: 8`; consider spark-bronze for parallel reads |

S3 IAM (scope to the target prefixes, e.g. `arn:aws:s3:::lake/bronze/*`):

| action | resource | why |
|--------|----------|-----|
| `s3:ListBucket` | `arn:aws:s3:::lake` (condition `s3:prefix` = `bronze/*`) | preflight, overwrite, commit checks |
| `s3:PutObject`, `s3:GetObject` | `arn:aws:s3:::lake/bronze/*` | write files; CopyObject reads the staged source |
| `s3:DeleteObject` | `arn:aws:s3:::lake/bronze/*` | staging cleanup, move, overwrite |
| `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts` | `arn:aws:s3:::lake/bronze/*` | failed uploads |
| `kms:GenerateDataKey`, `kms:Decrypt` | the bucket key | only with SSE-KMS |

Readers of bronze (silver) need only `s3:ListBucket` + `s3:GetObject`.

Database privileges (read only; the processor also runs inside a `READ ONLY` transaction):

- PostgreSQL: `CONNECT` on the database, `USAGE` on the schema, `SELECT` on the tables;
  `COPY … TO STDOUT` needs nothing more (no superuser, no `pg_read_server_files`).
  Works on hot-standby replicas.
- MySQL: `SELECT` on the tables (`GRANT SELECT ON crm.* TO 'bronze_reader'@'%'`).

Kubernetes notes: set `activeDeadlineSeconds`/`execution_timeout` for long tables; SIGTERM
on pod deletion stops the run cleanly (staging removed, exit 1) within the grace period;
tokio uses the CPU quota of the container (cgroup-aware) for its worker threads.

## Development and testing

```bash
make lint               # cargo fmt --check + clippy --all-targets -D warnings, pedantic via Cargo.toml (docs/code-style.md)
make test-unit          # cargo test: no database / S3 / Docker / network
make test-integration   # 6 suites against Postgres + MySQL + S3 (starts moto on :9103 if TEST_S3_ENDPOINT is unset)
make image              # docker build -> rust-bronze:dev
make smoke              # the image runs and rejects an invalid job with exit 2
make test-image         # smoke, then the image against the databases (local dir + S3), verified with pyarrow
make clean
```

Integration services come from the variables of `docs/component-contract.md`:
`TEST_PG_HOST/PORT/USER/PASSWORD` (default `localhost:5432`, `test/test`),
`TEST_MYSQL_HOST/PORT/USER/PASSWORD` (default `127.0.0.1:3306`, `test/test`),
`TEST_S3_ENDPOINT` (unset: moto is started), `TEST_S3_BUCKET` (`rust-bronze-test`).
Each test creates `rust_bronze_*` databases and drops them. The output is read back with
the Rust parquet reader **and** with pyarrow (`tests/verify_pyarrow.py`, an independent
implementation); the runner creates a venv with pyarrow/moto/boto3 under the cargo target
dir. Integration tests are `#[ignore]`d, so `cargo test` alone never needs services; run
them directly with `cargo test --test integration -- --ignored`.

Behind a TLS-intercepting proxy, build the image with
`make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/path/ca.crt"`
(the CA is a BuildKit secret, never stored in a layer).

## Troubleshooting

| symptom | cause / fix |
|---------|-------------|
| exit 2 `unknown field` | typo in the job; the message has the key path |
| exit 2 `environment variable X is not set` | the Secret is not mapped to the env var named in `password_env` |
| exit 1 `connecting to postgres … connection refused` / timeout | host/port, network policy, `connect_timeout_secs` |
| `no pg_hba.conf entry … no encryption` / RDS `rds.force_ssl` | set `tls: require` or `verify-full` |
| exit 1 `starting COPY …` | the server or proxy does not support COPY: `postgres_protocol: cursor` |
| `value … does not fit decimal(p,s)` | only with `unconstrained_numeric_scale`; raise it or leave it unset (string) |
| `invalid UTF-8 text` | a `SQL_ASCII` database or binary data in a text column; cast to `bytea` in the query |
| `the source already has a column named _source` | rename it in the query or `add_metadata_columns: false` |
| `cannot partition by … of type Float64` | partition by a string/int/date/timestamp/decimal column |
| MySQL `Lost connection … during query` on big tables | slow consumer: raise `mysql_net_write_timeout_secs` |
| S3 `InvalidAccessKeyId` / `403` | credentials; with IRSA check the service-account annotation and `AWS_ROLE_ARN` |
| S3 `http not allowed` | `allow_http: true` for a plain-http endpoint |
| warning `written as NULL` | infinity / NaN / zero dates in the source (documented above) |
| leftover `_staging-*` | a SIGKILLed run; readers ignore it, the next `overwrite` deletes it |

## Deviations and engine-specific choices

The spec leaves these to the engine; this one does:

- MySQL `TINYINT(1)` → bool by default; `TIME` → string; `BIT(n>1)` → uint64; unsigned → uint types.
- PostgreSQL unconstrained `numeric` → exact string by default (lossless); `interval`,
  `timetz`, arrays and other types → strings.
- Values Arrow cannot represent (`infinity` dates/timestamps, `NaN` numerics in a decimal
  column, MySQL zero dates) → NULL with a warning, instead of failing the run.
- Partition columns are not stored in the files (Spark/DuckDB behaviour) unless
  `keep_partition_columns: true`; values are hive-escaped (`:` → `%3A`).
- An unset `password_env` variable is an invalid job (exit 2).
- `target.path` at a bucket root or a filesystem root is refused (overwrite would delete
  everything there).
- TLS to the databases is an engine option here; the spec has no TLS key yet (suggested
  spec addition: `source.tls`).
