# Spark bronze processor

`spark-bronze` copies one PostgreSQL or MySQL table (or the result of a query) into the
lake as Parquet: the **bronze** layer of the medallion architecture, raw data with its
source types kept as closely as Parquet allows. It implements the
[bronze job spec v1](../../BRONZE_JOB_SPEC.md) with **PySpark 4.3.0 in local mode** inside
one container: the same job file, CLI and result as the DuckDB and Rust bronze processors.
Pick Spark for large tables, where parallel JDBC reads (several connections at once) pay off.

Airflow only orchestrates: a `kubernetes_pod` task of the YAML DAG factory starts this
image with the job; the container does all the work and exits.

```mermaid
flowchart LR
    subgraph Airflow["Airflow (orchestration only)"]
        T["kubernetes_pod task<br/>arguments: --job-json"]
    end
    subgraph Pod["spark-bronze pod (local[*])"]
        V["validate job<br/>exit 2 if invalid"] --> M["JDBC metadata + MIN/MAX<br/>(type overrides, bounds)"]
        M --> R["Spark JDBC read<br/>N partitions = N connections"]
        R --> W["write Parquet to<br/>target/_tmp-spark-bronze-&lt;run&gt;/"]
        W --> C["rename to part-NNNNN-&lt;run&gt;.parquet<br/>then apply mode"]
    end
    DB[("PostgreSQL / MySQL")]
    Lake[("Lake: local disk or S3<br/>bronze/&lt;domain&gt;/&lt;table&gt;")]
    T -- starts --> V
    DB -- JDBC --> M
    DB -- JDBC --> R
    C --> Lake
    C -. "last stdout line: result JSON" .-> T
```

## Contents

- [Quick start](#quick-start)
- [Job examples](#job-examples)
- [CLI](#cli)
- [engine_options.spark](#engine_optionsspark)
- [Type mapping](#type-mapping)
- [How a run writes](#how-a-run-writes)
- [S3 and MinIO](#s3-and-minio)
- [Performance tuning](#performance-tuning)
- [Airflow](#airflow)
- [Deployment requirements](#deployment-requirements)
- [Development](#development)
- [Troubleshooting](#troubleshooting)

## Quick start

```bash
cd processors/spark/bronze
make image                                   # -> spark-bronze:dev (about 2.6 GB on disk, 1.1 GB compressed)

# PostgreSQL -> a local folder
mkdir -p /tmp/lake && chmod 777 /tmp/lake    # the image runs as uid 10001
docker run --rm --network host -v /tmp/lake:/lake -e SOURCE_DB_PASSWORD=test spark-bronze:dev \
  --job-json '{"version": 1,
    "source": {"type": "postgres", "host": "localhost", "database": "app", "user": "test",
               "password_env": "SOURCE_DB_PASSWORD", "table": "public.orders"},
    "target": {"path": "/lake/bronze/sales/orders"}}'

# MySQL -> S3 (MinIO on localhost:9000)
docker run --rm --network host -e SOURCE_DB_PASSWORD=test \
  -e AWS_ACCESS_KEY_ID=minio -e AWS_SECRET_ACCESS_KEY=minio123 spark-bronze:dev \
  --job-json '{"version": 1,
    "source": {"type": "mysql", "host": "127.0.0.1", "database": "shop", "user": "test",
               "password_env": "SOURCE_DB_PASSWORD", "table": "orders"},
    "target": {"path": "s3://lake/bronze/shop/orders",
               "s3": {"endpoint_url": "http://localhost:9000", "allow_http": true}}}'
```

Logs go to stderr; stdout carries one line, the result:

```json
{"status": "ok", "engine": "spark", "layer": "bronze", "rows": 1000, "target": "/lake/bronze/sales/orders",
 "files": ["part-00000-0b6c2c1e-5f5e-4f43-9e43-3d1a4c3f6f0a.parquet"],
 "started_at": "2026-12-20T10:33:15Z", "finished_at": "2026-12-20T10:33:23Z",
 "run_id": "0b6c2c1e-5f5e-4f43-9e43-3d1a4c3f6f0a", "ingested_at": "2026-12-20T10:33:15.204417Z",
 "columns": [{"name": "id", "type": "bigint"}, {"name": "status", "type": "string"},
             {"name": "_ingested_at", "type": "timestamp"}, {"name": "_source", "type": "string"}]}
```

Without Docker (for development): `make venv jars`, then
`SPARK_BRONZE_JARS=.jars PYTHONPATH=src .venv/bin/python -m spark_bronze --job job.yaml`.
Java 17 or 21 must be on the `PATH`.

## Job examples

PostgreSQL, a big table read in parallel and partitioned by day:

```yaml
version: 1
source:
  type: postgres
  host: pg.internal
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
  spark:
    partition_column: id        # bounds computed with SELECT MIN(id), MAX(id)
    num_partitions: 8           # 8 concurrent JDBC connections
    driver_memory: 2g
  duckdb: {}                    # other engines' entries are ignored here
```

MySQL, an incremental query appended to the dataset, `tinyint(1)` kept as a number:

```yaml
version: 1
source:
  type: mysql
  host: mysql.internal
  port: 3306
  database: shop
  user: bronze_reader
  password_env: SOURCE_DB_PASSWORD
  query: >
    SELECT o.*, c.country FROM orders o JOIN customers c ON c.id = o.customer_id
    WHERE o.updated_at >= '2026-12-19'
target:
  path: /data/lake/bronze/shop/orders_incremental
  mode: append
engine_options:
  spark:
    partition_column: updated_at          # DATETIME: split into range predicates
    num_partitions: 4
    tinyint1_as_boolean: false
    connection_properties: {sslMode: REQUIRED}
```

## CLI

```
spark-bronze --job /path/to/job.yaml      # YAML or JSON file
spark-bronze --job-json '{"version": 1, ...}'
spark-bronze --version
```

| Exit | Meaning | stdout (one line) |
|------|---------|-------------------|
| 0 | success | `{"status": "ok", ...}` as above |
| 1 | runtime failure: connection, query, write, `error_if_exists` on a non-empty target, missing partition column | `{"status": "error", "error": "runtime_error", "message": ...}` |
| 2 | invalid job: unknown key, missing field, bad value, unset `password_env` variable, bad `custom_schema` — before any I/O | `{"status": "error", "error": "invalid_job", "message": ...}` |

Unknown keys are reported with a suggestion (`source.hots: unknown key (did you mean 'host'?)`).
Everything the JVM or a library prints on stdout is redirected to stderr, so stdout holds
only the result line. `SPARK_BRONZE_LOG_LEVEL` (default `INFO`) sets the processor's log level;
Spark's own JVM logs are limited to warnings.

## engine_options.spark

All optional; unknown keys are exit 2. Other engines' entries (`duckdb`, `rust`, ...) are ignored.

| Option | Type | Default | Meaning |
|--------|------|---------|---------|
| `partition_column` | string | — | Read in parallel, split on this column (numeric, date or timestamp; name as in the result). |
| `lower_bound`, `upper_bound` | int, or date / timestamp | `MIN`/`MAX` of the column | Range used to compute the split; rows outside it are still read (first / last partition). Both or neither. |
| `num_partitions` | int ≥ 1 | local cores | Number of partitions = concurrent connections = output files (unless `coalesce`). Needs `partition_column`. |
| `predicates` | list of SQL conditions | — | One partition per `WHERE` condition (alternative to `partition_column`). Rows matching none are skipped, rows matching several are duplicated: make them disjoint and complete. |
| `query_timeout` | int (seconds) | none | JDBC statement timeout. |
| `session_init_statement` | SQL | see below | Replaces the statement run on every connection (default: UTC session time zone + read-only session). |
| `connection_properties` | map | see below | Extra JDBC driver properties (`sslmode`, `sslMode`, `connectTimeout`, ...). `user`/`password` and Spark option names are refused. |
| `custom_schema` | Spark DDL | — | Read columns as other types, e.g. `"amount DECIMAL(38,6), code STRING"`. Merged with the automatic overrides (yours win). |
| `tinyint1_as_boolean` | bool | `true` | MySQL only: `tinyint(1)` as boolean (`true`) or int8 (`false`). |
| `max_records_per_file` | int | none | Split output files above this many rows. |
| `coalesce` | int | none | Merge into at most N output files (also reduces read parallelism). |
| `cores` | int | all (`local[*]`) | Spark threads (`local[N]`); set to the pod's CPU limit. |
| `driver_memory` | e.g. `512m`, `2g` | `1g` | JVM heap. |
| `spark_conf` | map | — | Extra Spark settings (`spark.*`). `spark.master`, `spark.driver.memory`, `spark.driver.extraClassPath`, `spark.driver.extraJavaOptions`, `spark.sql.session.timeZone` and `spark.sql.parquet.outputTimestampType` are managed by the processor. |

Connection defaults set by the processor:

| | PostgreSQL (pgjdbc 42.7.15) | MySQL (Connector/J 9.7.0) |
|--|--|--|
| Streaming | `fetchsize` = `source.fetch_size` (default 10 000), autocommit off | `useCursorFetch=true` + `fetchsize` (server-side cursor) |
| Time zone | JVM and session in UTC (`SET TIME ZONE 'UTC'`) | `connectionTimeZone=UTC`, `forceConnectionTimeZoneToSession=true`, `SET time_zone='+00:00'` |
| Safety | `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY` | `transaction_read_only = ON` |
| Other | `ApplicationName=spark-bronze`, `tcpKeepAlive=true` | `zeroDateTimeBehavior=CONVERT_TO_NULL`, `yearIsDateType=false`, `characterEncoding=UTF-8`, `tcpKeepAlive=true` |

`connectionTimeZone`, `forceConnectionTimeZoneToSession`, `tinyInt1isBit` and
`yearIsDateType` cannot be overridden: the type contract depends on them.

## Type mapping

Before the read, the processor asks the driver for the result's column types and reads the
few types Spark maps badly as something better (Spark's `customSchema`).

| PostgreSQL | Parquet | | MySQL | Parquet |
|-----------|---------|--|-------|---------|
| `smallint` / `integer` / `bigint` | int16 / int32 / int64 | | `tinyint` / `smallint` / `mediumint` / `int` / `bigint` | int8 / int16 / int32 / int32 / int64 |
| `real` / `double precision` | float / double | | `int unsigned` / `bigint unsigned` | int64 / decimal(20,0) (widened) |
| `numeric(p,s)`, p ≤ 38 | decimal(p,s) | | `float` / `double` | float / double |
| `numeric(p,s)`, p > 38 | **string** (exact) | | `decimal(p,s)`, p ≤ 38 / p > 38 | decimal(p,s) / **string** |
| `numeric` (no precision) | decimal(38,18) — see below | | `tinyint(1)`, `bool` | boolean (int8 with `tinyint1_as_boolean: false`) |
| `boolean`, `bit(1)` | boolean | | `bit(1)` / `bit(n>1)` | boolean / int64 (the bit value) |
| `text`, `varchar`, `char(n)` (padded by PG), enums | string | | `char`, `varchar`, `text`, `enum`, `set` | string (no padding added) |
| `date` | date32 | | `date` | date32 |
| `timestamp` | timestamp(us), isAdjustedToUTC=false | | `datetime` | timestamp(us), isAdjustedToUTC=false |
| `timestamptz` | timestamp(us, UTC), converted to UTC | | `timestamp` | timestamp(us, UTC) |
| `time`, `timetz` | **string** (`13:14:15.5`, `13:14:15+02`) | | `time` | **string** (may exceed 24h: `-838:59:59`) |
| `json`, `jsonb`, `uuid`, `interval`, `inet`, `xml`, `money`, ranges, geometric | string | | `json` | string |
| `bytea` | binary | | `blob`, `binary`, `geometry` | binary (geometry as WKB with SRID prefix) |
| arrays (`int[]`, `text[]`) | list<…> | | `year` | int16 |
| `oid` | decimal(20,0) | | `'0000-00-00'` dates | NULL |

Plus `_ingested_at` (timestamp(us, UTC), one value per run) and `_source` (string,
`postgres://host:5432/db/schema.table` or `.../query`) unless `add_metadata_columns: false`.

Deviations from the spec's general rule, all deliberate:

- PostgreSQL arrays stay Parquet lists (not strings); `bytea` / MySQL blobs stay binary.
- MySQL unsigned integers are widened (Parquet through Spark has no unsigned types).
- Unconstrained PostgreSQL `numeric` becomes decimal(38,18): values with more than 18
  decimals are rounded, values ≥ 10^20 fail the run. Use `custom_schema: "col STRING"`
  for lossless text if your data needs it.
- `money` is the server's locale-formatted text (`$12.34`).

## How a run writes

1. `error_if_exists`: fail (exit 1) if the target holds any file, before reading the source.
2. Spark writes into `<target>/_tmp-spark-bronze-<run id>/` (ignored by readers: it starts with `_`).
3. Every Parquet file gets its final name `part-<5 digits>-<run id>.parquet`, numbered over
   the whole run, inside its hive directory (`order_date=2026-12-19/`), and is moved into place.
4. `overwrite`: only after every new file is in place are the previous files deleted (and
   old partition directories that became empty). If a move fails, the moved files are
   removed again: the previous dataset is left as it was. `append` never touches existing files.
5. The staging prefix is deleted, success or not.

An empty result writes one Parquet file with the schema and no rows; with `partition_by`
Spark cannot write an empty partitioned file, so nothing is written and `rows` is `0`.
One writer per target at a time: concurrent runs on the same path are not supported.

## S3 and MinIO

`s3://bucket/prefix` is read through Hadoop's S3A connector (`hadoop-aws` 3.5.0 + AWS SDK
v2 bundle 2.61.4, baked into the image).

- **Credentials**: the AWS SDK default chain — `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`
  / `AWS_SESSION_TOKEN` env vars (local MinIO), web identity (IRSA on EKS), EKS Pod
  Identity / container credentials, profile, instance profile. Never in the job file.
- `target.s3.endpoint_url` switches to path-style access (MinIO, LocalStack, moto);
  `allow_http: true` is required for a plain-http endpoint. `region` defaults to `us-east-1`.
- A whole bucket (`s3://bucket`) is refused as a target so that `overwrite` cannot empty it.
- Renames on S3 are server-side copies; the processor renames each file once.

## Performance tuning

- **Parallel reads** are the main lever: `partition_column` on an indexed, evenly spread
  column (primary key, creation date) with `num_partitions` around the pod's CPU count.
  Each partition is one connection: mind the database's connection limit and load.
- `fetch_size` 10 000–50 000 for wide-but-short rows; lower for very wide rows.
- `driver_memory` 1g handles most tables (rows stream through; nothing is cached). Raise
  it for very wide rows or many partitions, and keep the pod's memory limit ~1.5× it.
- `cores` = the pod's CPU limit (Java detects container limits, but explicit is clearer).
- `max_records_per_file` (e.g. 5 000 000) keeps files reasonable; `coalesce` merges small
  files from many partitions.
- `compression: zstd` gives ~20–30 % smaller files than snappy for similar CPU.
- JVM start costs ~5 s per run; for tiny tables the DuckDB processor is faster.

## Airflow

A pipeline YAML for the DAG factory (`airflow/dags/domains/<domain>/<pipeline>.yaml`):

```yaml
start_date: 2026-01-01
schedule: "0 3 * * *"
tasks:
  - task_id: extract_orders
    operator: kubernetes_pod
    image: ghcr.io/org/data-stack/spark-bronze:1.0.0
    arguments:
      - --job-json
      - >-
        {"version": 1,
         "source": {"type": "postgres", "host": "pg.sales.svc", "database": "sales",
                    "user": "bronze_reader", "password_env": "SOURCE_DB_PASSWORD",
                    "table": "public.orders"},
         "target": {"path": "s3://lake/bronze/sales/orders", "compression": "zstd"},
         "engine_options": {"spark": {"partition_column": "id", "num_partitions": 4,
                                      "cores": 4, "driver_memory": "2g"}}}
    resources:
      requests: {cpu: "2", memory: 2Gi}
      limits: {cpu: "4", memory: 3Gi}
    secrets:
      - {secret: sales-db, key: password, env: SOURCE_DB_PASSWORD}
      # only where IRSA is not available (e.g. MinIO on a dev cluster):
      - {secret: lake-s3, key: access_key_id, env: AWS_ACCESS_KEY_ID}
      - {secret: lake-s3, key: secret_access_key, env: AWS_SECRET_ACCESS_KEY}
    volumes:
      - {name: scratch, mount_path: /tmp, host_path: /tmp/spark-bronze}   # or an emptyDir via a PVC
    get_logs: true
    on_finish_action: delete_pod
  - task_id: done
    operator: empty
    upstream: extract_orders
```

The task fails when the container exits non-zero (1 or 2); the result line is in the task log.

## Deployment requirements

| Item | Value |
|------|-------|
| Image | `<registry>/spark-bronze:<tag>` (2.6 GB on disk, 1.1 GB compressed: Python 3.12 slim, Temurin JRE 21, PySpark 4.3.0, JDBC drivers, hadoop-aws + AWS SDK bundle) |
| Runs as | a one-off Kubernetes pod per extraction (started by Airflow); a batch job, exits when done |
| User | non-root, uid 10001 (`fsGroup` / writable volume needed for local-disk targets) |
| Ports | none exposed (Spark binds only to 127.0.0.1; the UI is disabled) |
| Env (required) | the variable named by `source.password_env` (if the database needs a password) |
| Env (optional) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_REGION`, `AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE` (IRSA, injected by EKS), `SPARK_BRONZE_LOG_LEVEL`; `SPARK_BRONZE_JARS` and `JAVA_HOME` are set in the image |
| Secrets | the database password; S3 keys only where IRSA / Pod Identity is not available |
| Service account | on EKS, one annotated with `eks.amazonaws.com/role-arn` for the S3 role (IRSA) |
| Volumes | `/tmp` must be writable: Spark scratch and S3A upload buffers (an `emptyDir`, size ≈ 2 × the largest output file per core); a volume for local-disk targets |
| Network | egress to the database port and to S3 (or the MinIO endpoint); nothing else, no downloads at run time |
| Filesystem | writes only to the target and `/tmp` |
| S3 settings from env | for `s3://` paths, job `s3` keys win; unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (`true`/`false`); see the spec's "S3 settings from the environment" |

Sizing (`cores` = CPU limit; `driver_memory` ≈ 65 % of the memory limit):

| Job | Rows | CPU request / limit | Memory request / limit | engine_options.spark |
|-----|------|---------------------|------------------------|----------------------|
| small | < 1 M | 500m / 1 | 1Gi / 1536Mi | `cores: 1`, `driver_memory: 1g` |
| medium | 1–50 M | 1 / 2 | 2Gi / 3Gi | `cores: 2`, `driver_memory: 2g`, `num_partitions: 4` |
| large | 50 M+ | 2 / 4 | 4Gi / 6Gi | `cores: 4`, `driver_memory: 4g`, `num_partitions: 8–16`, `max_records_per_file` |

S3 permissions (IAM policy of the role), write access only on the target prefixes:

| Action | Resource | Why |
|--------|----------|-----|
| `s3:ListBucket` | `arn:aws:s3:::<bucket>` (condition `s3:prefix` = `<prefix>/*`) | list existing files (modes), S3A directory probes |
| `s3:GetObject` | `arn:aws:s3:::<bucket>/<prefix>/*` | server-side copy staging → final name, S3A probes |
| `s3:PutObject`, `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts` | `arn:aws:s3:::<bucket>/<prefix>/*` | write files (multipart for large files) |
| `s3:DeleteObject` | `arn:aws:s3:::<bucket>/<prefix>/*` | remove staging files and, for `overwrite`, the old dataset |
| `s3:ListBucketMultipartUploads` (optional) | `arn:aws:s3:::<bucket>` | S3A cleanup of aborted uploads |

No read access to other prefixes is needed. With SSE-KMS buckets add `kms:GenerateDataKey`
and `kms:Decrypt` on the key.

Database privileges, read only:

- PostgreSQL: `CONNECT` on the database, `USAGE` on the schema, `SELECT` on the tables /
  views. A read replica works (the session is read-only anyway).
- MySQL: `SELECT` on the tables / views (`GRANT SELECT ON shop.* TO 'bronze_reader'@'%'`).
  The server-side cursor uses the server's temporary space for large results.
- No replication, DDL or write privileges. Each run opens `num_partitions` + 1 connections.

## Development

```bash
make lint               # ruff check, ruff format --check, mypy --strict, flake8 complexity (docs/code-style.md)
make test-unit          # < 1 s: no database, no S3, no Docker, no JVM
make test-integration   # ~5 min: real Postgres + MySQL + S3, one Spark JVM per CLI run
make image              # spark-bronze:dev   (IMAGE_REGISTRY, IMAGE_TAG, DOCKER_BUILD_ARGS, BUILD_CA)
make test-image         # 3 end-to-end runs of the image (Postgres -> volume, MySQL -> S3, invalid job)
make clean
```

`make venv` creates `.venv` (uv if available) from `requirements-dev.txt`; `make jars`
downloads the jars of `jars.lock` into `.jars` (checksums verified). Both can live
elsewhere: `make test-integration VENV=/tmp/sb-venv JARS_DIR=/tmp/sb-jars`.

Integration services follow [docs/component-contract.md](../../../docs/component-contract.md):
`TEST_PG_HOST/PORT/USER/PASSWORD` (default `localhost:5432`, `test`/`test`),
`TEST_MYSQL_*` (default `127.0.0.1:3306`), `TEST_S3_ENDPOINT` (unset: the suite starts its
own moto server on `SPARK_BRONZE_MOTO_PORT`, default 9101) and `AWS_*` (default `test`).
Each run creates and drops its own databases `spark_bronze_it_<random>` and bucket
`spark-bronze-it-<random>`. The PostgreSQL test database has a non-UTC default time zone on
purpose. Tests run Spark with `cores: 2` and `driver_memory: 768m`.

Behind a TLS-intercepting proxy, build with the proxy CA as a BuildKit secret (not stored
in any layer):

```bash
make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY" BUILD_CA=/path/ca.crt
```

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| exit 2 `source.password_env: environment variable X is not set` | the Kubernetes secret is not mapped to that env var |
| exit 1 `no jars in ...` | running outside the image: `make jars` and `SPARK_BRONZE_JARS=.jars` |
| `Public Key Retrieval is not allowed` (MySQL) | `caching_sha2_password` without TLS: use TLS (`sslMode: REQUIRED`) or, on trusted networks, `connection_properties: {allowPublicKeyRetrieval: true}` |
| `NUMERIC_VALUE_OUT_OF_RANGE` / decimal precision exceeds 38 | unconstrained `numeric` with huge values: `custom_schema: "col STRING"` |
| `cannot execute ... in a read-only transaction` | the query calls a function that writes; set `session_init_statement` without the read-only part |
| `Java gateway process exited before sending its port number` | no Java on the PATH (outside the image) or too little memory for `driver_memory` |
| out of memory in the pod | raise the memory limit to ~1.5 × `driver_memory`, lower `fetch_size`, add partitions |
| S3 `403` / `No AWS Credentials provided` | no env keys and no IRSA role on the service account; check `aws sts get-caller-identity` from the pod |
| S3 to MinIO fails with `UnknownHost bucket.minio` | set `target.s3.endpoint_url` (enables path-style access) |
| slow first write on S3 | expected: Spark commits then the processor renames (server-side copies) |
| many tiny files | fewer `num_partitions`, or `coalesce` |
