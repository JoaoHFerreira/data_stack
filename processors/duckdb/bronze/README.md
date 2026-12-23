# DuckDB bronze processor

Copies a PostgreSQL or MySQL table, or the result of a query, into the lake as Parquet,
on local disk or S3, using [DuckDB](https://duckdb.org). It implements the shared
[bronze job spec](../../BRONZE_JOB_SPEC.md): the same job file works with the Spark and
Rust bronze processors.

DuckDB is the engine for **small and medium tables**, roughly up to a few tens of
millions of rows or a few GB. It starts in well under a second, runs in one container
with modest memory, and streams rows from the database into Parquet without loading the
table into Python.

| Choose | When |
|--------|------|
| **DuckDB** (this) | most tables: fast start, one small pod, simplest to operate |
| [Spark](../../spark/bronze) | very large tables that need a parallel JDBC read split by a column |
| [Rust](../../rust/bronze) | high volume with the lowest memory and CPU per row |

```mermaid
flowchart LR
    AF["Airflow task<br/>kubernetes_pod"] -->|"--job / --job-json"| P
    subgraph P["duckdb-bronze pod"]
        V["validate job<br/>(exit 2 if invalid)"] --> X["DuckDB + postgres/mysql scanner<br/>streams rows"]
        X --> W["COPY ... (FORMAT parquet)<br/>into a hidden staging prefix"]
        W --> M["publish: rename to part-NNNNN-uuid.parquet<br/>overwrite deletes old files last"]
    end
    DB[("PostgreSQL / MySQL")] --> X
    M --> L[("lake: local path or s3://.../bronze/...")]
    M -->|"last stdout line: JSON result"| AF
```

## Contents

- [Quick start](#quick-start)
- [Job examples](#job-examples)
- [CLI](#cli)
- [engine_options.duckdb](#engine_optionsduckdb)
- [Type mapping](#type-mapping)
- [S3 and MinIO](#s3-and-minio)
- [Extensions](#extensions)
- [Airflow](#airflow)
- [Deployment requirements](#deployment-requirements)
- [Development](#development)
- [Troubleshooting](#troubleshooting)

## Quick start

```bash
cd processors/duckdb/bronze
make image                                    # builds duckdb-bronze:dev
docker run --rm --network host -e DB_PASSWORD=secret -v /tmp/lake:/lake duckdb-bronze:dev \
  --job-json '{"version": 1,
    "source": {"type": "postgres", "host": "localhost", "database": "app",
               "user": "reader", "password_env": "DB_PASSWORD", "table": "public.orders"},
    "target": {"path": "/lake/bronze/sales/orders"}}'
```

The last line of stdout is the result:

```json
{"status": "ok", "engine": "duckdb", "layer": "bronze", "rows": 1000,
 "target": "/lake/bronze/sales/orders",
 "files": ["part-00000-528def99-d69b-4066-84f3-24689adbb713.parquet"],
 "started_at": "2026-12-20T15:29:42Z", "finished_at": "2026-12-20T15:29:42Z",
 "run_id": "528def99-d69b-4066-84f3-24689adbb713", "ingested_at": "2026-12-20T15:29:42.118203Z",
 "columns": [{"name": "id", "type": "bigint"}, {"name": "status", "type": "string"},
             {"name": "_ingested_at", "type": "timestamp"}, {"name": "_source", "type": "string"}]}
```

Without Docker: `uv sync --all-groups`, then `uv run duckdb-bronze-extensions install
--dir .duckdb-extensions`, then `DUCKDB_BRONZE_EXTENSION_DIR=.duckdb-extensions uv run
duckdb-bronze --job job.yaml`.

## Job examples

PostgreSQL table to S3, partitioned, with zstd:

```yaml
version: 1
source:
  type: postgres
  host: commerce-db.internal
  database: commerce
  user: bronze_reader
  password_env: SOURCE_DB_PASSWORD
  table: sales.orders
  fetch_size: 50000
target:
  path: s3://acme-lake-bronze/sales/orders
  mode: overwrite
  compression: zstd
  partition_by: [order_date]
  s3: {region: eu-west-1}
engine_options:
  duckdb:
    memory_limit: 1GB
    threads: 2
    compression_level: 9
    file_size_bytes: 256MB
```

MySQL query appended to a local folder:

```yaml
version: 1
source:
  type: mysql
  host: operations-db.internal
  database: operations
  user: bronze_reader
  password_env: SOURCE_DB_PASSWORD
  query: SELECT * FROM stock_movements WHERE moved_at >= NOW() - INTERVAL 1 DAY
target:
  path: /lake/bronze/operations/stock_movements
  mode: append
engine_options:
  duckdb:
    mysql_tinyint1_as_boolean: true
```

## CLI

```
duckdb-bronze --job PATH            # YAML or JSON file
duckdb-bronze --job-json 'JSON'     # the job inline
duckdb-bronze-extensions install [--source pypi|official] [--repository URL] [--dir DIR]
duckdb-bronze-extensions verify [--dir DIR]
```

| Exit code | Meaning |
|-----------|---------|
| 0 | success; the last stdout line is the JSON result |
| 1 | runtime failure: connection, query or write |
| 2 | invalid job: unknown key, missing or wrong value; detected before any I/O |

Logs go to stderr and never contain passwords (they are redacted). Set the level with
`LOG_LEVEL` (default `INFO`).

## engine_options.duckdb

Every key is optional; unset means DuckDB's default. Entries for other engines
(`engine_options.spark`, `engine_options.rust`) are ignored.

| Key | Type | Effect |
|-----|------|--------|
| `memory_limit` | size, e.g. `512MB`, `2GB` | DuckDB memory cap; above it DuckDB spills to `temp_directory` |
| `threads` | int ≥ 1 | worker threads; match the pod's CPU limit |
| `temp_directory` | path | where to spill when over `memory_limit` |
| `preserve_insertion_order` | bool, default `true` | `false` lowers memory on big tables when order does not matter |
| `row_group_size` | int | rows per Parquet row group |
| `row_groups_per_file` | int ≥ 1 | start a new file after this many row groups |
| `file_size_bytes` | int or size | start a new file after about this many bytes |
| `compression_level` | 1–22 | zstd level; only with `target.compression: zstd` |
| `write_partition_columns` | bool, default `false` | also keep `partition_by` columns inside the files |
| `mysql_tinyint1_as_boolean` | bool, default `false` | read MySQL `TINYINT(1)` / `BOOLEAN` as boolean instead of int8 |

## Type mapping

Verified by the integration tests (`tests/integration/test_postgres.py`, `test_mysql.py`).

| PostgreSQL | Parquet (Arrow) | | MySQL | Parquet (Arrow) |
|------------|-----------------|-|-------|-----------------|
| `smallint` / `integer` / `bigint` | int16 / int32 / int64 | | `TINYINT` / `SMALLINT` / `MEDIUMINT`, `INT` / `BIGINT` | int8 / int16 / int32 / int64 |
| `numeric(p,s)` | decimal128(p,s) | | `BIGINT UNSIGNED` | uint64 |
| `numeric` without (p,s) | string (exact text) | | `DECIMAL(p,s)`, p ≤ 38 | decimal128(p,s) |
| `real` / `double precision` | float32 / float64 | | `DECIMAL` with p > 38 | string (exact text) |
| `boolean` | bool | | `TINYINT(1)` / `BOOLEAN` | int8, or bool with `mysql_tinyint1_as_boolean` |
| `date` | date32 | | `FLOAT` / `DOUBLE` | float32 / float64 |
| `timestamp` | timestamp(us) | | `DATE` / `YEAR` | date32 / int32 |
| `timestamptz` | timestamp(us, UTC) | | `DATETIME` | timestamp(us), no zone |
| `text`, `varchar`, `char`, enums | string | | `TIMESTAMP` | timestamp(us, UTC) |
| `json` / `jsonb`, `uuid`, arrays | string | | `JSON`, `ENUM`, `SET`, `TIME`, text | string |
| `bytea` | binary | | `BLOB`, `BINARY`, `BIT` | binary |

`_ingested_at` is timestamp(us, UTC) and `_source` is a string, as the spec says.
Column names are kept exactly, including case and spaces.

## S3 and MinIO

- Paths: `s3://bucket/prefix`. The `target.s3` block sets `endpoint_url` (MinIO,
  LocalStack, moto), `region` and `allow_http`.
- Credentials come from the AWS default chain: `AWS_ACCESS_KEY_ID` /
  `AWS_SECRET_ACCESS_KEY` (local MinIO), or IRSA / web identity on EKS, with no static keys.
- Listing, moving staged files to their final names and deleting old files use boto3.
  Writing the Parquet files uses DuckDB's httpfs.

## Extensions

DuckDB needs three extensions that are not in the wheel: `postgres_scanner`,
`mysql_scanner` and `httpfs`. They are **installed at build time and only loaded at run
time**, so the container never downloads code. Two sources:

- `pypi` (default): the `duckdb-extension-*` wheels on PyPI carry the official binaries,
  signed by DuckDB. This works wherever PyPI works, including this repository's sandbox,
  where extensions.duckdb.org is blocked.
- `official`: `INSTALL` from extensions.duckdb.org or a mirror (`--repository`).

Either way the signature is checked (`allow_unsigned_extensions = false`), and
autoinstall and autoload stay off. An extension works only with the DuckDB version it was built for, so
`pyproject.toml` pins one exact version, on `duckdb-extension-httpfs`, and `uv.lock` holds DuckDB and the other
two at the same one.

## Airflow

A task in a DAG factory pipeline (`airflow/dags/domains/<domain>/<pipeline>.yaml`):

```yaml
- task_id: extract_orders
  operator: kubernetes_pod
  image: duckdb-bronze:1.0.0          # the registry is prepended from DAG_FACTORY_IMAGE_REGISTRY
  service_account_name: bronze-runner # IRSA role allowed to write the bronze bucket
  arguments:
    - --job-json
    - '{"version": 1, "source": {"type": "postgres", "host": "commerce-db", "database": "commerce",
        "user": "bronze_reader", "password_env": "SOURCE_DB_PASSWORD", "table": "sales.orders"},
        "target": {"path": "s3://acme-lake-bronze/sales/orders/{{ ds }}"}}'
  secrets:
    - {secret: commerce-db, key: password, env: SOURCE_DB_PASSWORD}
  env_from:
    - {secret: lake-s3-credentials, optional: true}   # local MinIO keys only
  resources:
    requests: {cpu: 500m, memory: 512Mi}
    limits: {cpu: "1", memory: 1Gi}
  execution_timeout: 1h
```

## Deployment requirements

| Item | Value |
|------|-------|
| Image | `duckdb-bronze:<tag>` (about 725 MB: Python 3.12 slim, DuckDB, boto3, the three extensions) |
| Runs as | a one-off Kubernetes pod per extraction (started by Airflow); exits when done |
| User | non-root, uid 10001 |
| Ports | none |
| Env (required) | the one named by `source.password_env` |
| Env (optional) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_REGION`, `LOG_LEVEL`, `DUCKDB_BRONZE_EXTENSION_DIR` (set in the image) |
| Secrets | the database password; S3 keys only where IRSA is not available (local MinIO) |
| Volumes | none required; for spills, mount an `emptyDir` and set `temp_directory` |
| Filesystem | writes only to the target (and `temp_directory` when set) |
| S3 settings from env | for `s3://` paths, job `s3` keys win; unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (`true`/`false`); see the spec's "S3 settings from the environment" |

Sizing (set `memory_limit` to about 75% of the memory limit and `threads` to the CPU limit):

| Job | Rows | CPU request / limit | Memory request / limit |
|-----|------|---------------------|------------------------|
| small | < 1 M | 250m / 500m | 256Mi / 512Mi |
| medium | 1–20 M | 500m / 1 | 512Mi / 1Gi |
| large | 20–100 M | 1 / 2 | 1Gi / 2Gi (+ `temp_directory`) |

S3 permissions for the target prefix (`<bucket>/<prefix>/*`):

| Action | Why |
|--------|-----|
| `s3:ListBucket` (on the bucket, condition `s3:prefix`) | find existing files for overwrite / error_if_exists |
| `s3:PutObject`, `s3:AbortMultipartUpload` | write the staged files |
| `s3:GetObject` | server-side copy from staging to final names |
| `s3:DeleteObject` | remove staging files and, for overwrite, the old dataset |

Database privileges: read only, `SELECT` on the tables or views queried (PostgreSQL also
needs `USAGE` on the schema). No replication rights.

## Development

```bash
make lint               # ruff check, ruff format --check, mypy, flake8 complexity (docs/code-style.md)
make test-unit          # no database, no S3, no Docker
make test-integration   # Postgres + MySQL from TEST_PG_* / TEST_MYSQL_*, S3 from TEST_S3_ENDPOINT or a local moto
make image              # duckdb-bronze:dev  (IMAGE_REGISTRY, IMAGE_TAG, DOCKER_BUILD_ARGS)
make test-image         # the built image: its extensions load (make smoke), and it extracts from both databases
```

Integration test defaults follow [docs/component-contract.md](../../../docs/component-contract.md):
Postgres `localhost:5432` and MySQL `127.0.0.1:3306`, both with `test` / `test`. Each run
creates and drops its own databases, prefixed `duckdb_bronze_`.

Behind a TLS-intercepting proxy, build with the proxy CA as a secret:

```bash
make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/path/ca.crt"
```

## Troubleshooting

| Symptom | Cause and fix |
|---------|---------------|
| exit 2 with `unknown key ...` | a typo in the job: the message names the full path of the key |
| `extension ... not found`, `Install it with ...` | running outside the image: `duckdb-bronze-extensions install --dir DIR` and set `DUCKDB_BRONZE_EXTENSION_DIR` |
| `Out of Memory Error` | set `memory_limit` lower than the pod limit and `temp_directory` on an `emptyDir`; or `preserve_insertion_order: false` |
| `error_if_exists`: target not empty | intended: the target already holds files; use `append` or `overwrite` |
| S3 `AccessDenied` on delete or copy | the role misses `s3:DeleteObject` / `s3:GetObject` on the prefix (see the table above) |
| MySQL booleans arrive as 0/1 | `TINYINT(1)` is an integer by default; set `mysql_tinyint1_as_boolean: true` |
| `numeric` arrives as string | PostgreSQL `numeric` without precision has no fixed scale, so it is kept as exact text; declare `numeric(p,s)` or cast in the query |
