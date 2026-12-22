# DuckDB silver processor

`duckdb-silver` turns a **bronze** Parquet dataset (a raw copy of a source table, written
by any `*-bronze` processor) into a **silver** dataset: renamed, cleaned, typed, filtered,
deduplicated and validated, with lineage and audit columns. It implements the shared,
engine-independent contract [`processors/SILVER_JOB_SPEC.md`](../../SILVER_JOB_SPEC.md);
the Spark and Rust silver engines will implement the same file, so a job can move between
engines without changes.

Airflow only orchestrates: a `kubernetes_pod` task starts this image with a job; all the
compute happens inside the container.

```mermaid
flowchart LR
  subgraph lake[Lake: local disk or S3]
    B[(bronze/&lt;domain&gt;/&lt;table&gt;)]
    S[(silver/&lt;domain&gt;/&lt;table&gt;)]
    Q[(quarantine/&lt;domain&gt;/&lt;table&gt;)]
  end
  A[Airflow DAG factory<br/>kubernetes_pod] -->|--job / --job-json| P[duckdb-silver pod]
  B --> P
  P --> S
  P -->|rejected rows + _rejection_reason| Q
```

## Contents

[Where it fits](#where-it-fits) · [Curation pipeline](#curation-pipeline) ·
[Quick start](#quick-start) · [Job examples](#job-examples) · [CLI](#cli) ·
[engine_options.duckdb](#engine_optionsduckdb) · [Types and casts](#types-and-casts) ·
[Quality rules](#quality-rules) · [Write modes](#write-modes-and-the-cost-of-merge) ·
[S3 and MinIO](#s3-and-minio) · [Why pyarrow for I/O](#why-pyarrow-for-io) ·
[Performance](#performance) · [Airflow](#airflow) ·
[Deployment requirements](#deployment-requirements) · [Development](#development) ·
[Troubleshooting](#troubleshooting)

## Where it fits

| Layer | What | Who |
|-------|------|-----|
| bronze | source tables copied as Parquet, plus `_ingested_at` / `_source` | `processors/<engine>/bronze` |
| **silver** | curated, typed, deduplicated, validated tables | **this processor** (and the Spark / Rust silver engines) |
| hot tables | high-frequency changes (CDC) applied to a table format | `cdc/` |
| gold | business aggregates | [`processors/duckdb/gold`](../gold/README.md) |

Choose DuckDB for small and medium tables (up to tens of millions of rows per run on one
pod); Spark for large ones; Rust for the smallest footprint.

## Curation pipeline

Every step is optional and declarative; they always run in this order:

```mermaid
flowchart TD
  R["1 read bronze<br/>(source.where, hive partitions as strings)"] --> S["2 select / exclude → rename → snake_case"]
  S --> C["3 trim → null_values → empty_to_null → lowercase / uppercase"]
  C --> T["4 cast to target types<br/>(failures flagged, value NULL)"]
  T --> D["5 defaults for NULLs"]
  D --> F["6 filters<br/>(rows with cast failures are never filtered)"]
  F --> Q1["7 row rules + cast failures<br/>→ keep / warn / drop / quarantine / fail"]
  Q1 --> DD["8 deduplicate by keys, latest wins"]
  DD --> Q2["9 unique rules"]
  Q2 --> G["10 gates: fail rules, max_rejected_rows / ratio"]
  G --> A["11 audit: _silver_processed_at, _record_hash"]
  A --> W["write silver (overwrite / overwrite_partitions / append / merge / error_if_exists)<br/>+ quarantine"]
```

On DuckDB each step is SQL over Arrow data; the intermediate results are DuckDB temporary
tables (spilled to disk when they exceed `memory_limit`), so bronze is read once.

## Quick start

```bash
cd processors/duckdb/silver
uv sync --all-groups                       # Python 3.12, duckdb 2.0.1, pyarrow 26
uv run duckdb-silver --job examples/orders.yaml    # edit the /lake/ paths first
```

With the image (`make image` first):

```bash
docker run --rm -v "$PWD/lake:/lake" duckdb-silver:dev --job-json '{
  "version": 1,
  "source": {"path": "/lake/bronze/crm/customers"},
  "transform": {"snake_case": true, "trim": true, "empty_to_null": true,
                "cast": {"customer_id": "bigint", "signup_date": "date"}},
  "deduplicate": {"keys": ["customer_id"]},
  "target": {"path": "/lake/silver/crm/customers"}}'
```

The last stdout line is the result:

```json
{"status": "ok", "engine": "duckdb", "layer": "silver", "mode": "overwrite", "rows_in": 7,
 "rows_filtered": 0, "rows_deduplicated": 1, "rows_rejected": 4, "rows_quarantined": 4, "rows_out": 2,
 "quality": [{"rule": "cast_failed:order_id", "action": "quarantine", "violations": 1}, ...],
 "rows_total": 2, "files": ["is_paid=true/part-00000-<run uuid>.parquet"],
 "run_id": "<run uuid>", "columns": [{"name": "order_id", "type": "bigint", "source": "NumPedido"}, ...], ...}
```

Always `rows_in = rows_filtered + rows_deduplicated + rows_rejected + rows_out`.

## Job examples

### A messy ERP table, end to end

[`examples/orders.yaml`](examples/orders.yaml): Portuguese column names, Brazilian number
formats (`1.234,50`), `dd/mm/yyyy` dates, `S`/`N` booleans, duplicates, bad values.

```yaml
version: 1
source: {path: /lake/bronze/erp/orders}
transform:
  rename: {NumPedido: order_id, Cliente: customer, VlrTotal: amount, DtPedido: ordered_at, Pago: is_paid}
  trim: true
  empty_to_null: true
  null_values: ["N/A", "NULL", "-"]
  cast:
    order_id: bigint
    amount: {type: "decimal(12,2)", decimal_separator: ",", thousands_separator: "."}
    ordered_at: {type: timestamp, format: "%d/%m/%Y %H:%M:%S"}
    is_paid: {type: boolean, true_values: ["S"], false_values: ["N"]}
  defaults: {customer: unknown}
deduplicate: {keys: [order_id], order_by: [ordered_at, _ingested_at]}
quality:
  on_cast_error: quarantine
  rules:
    - {type: not_null, columns: [order_id, ordered_at], action: quarantine}
    - {type: range, column: amount, min: 0, action: quarantine}
    - {type: unique, columns: [order_id], action: fail}
  max_rejected_ratio: 0.5
  quarantine: {path: /lake/quarantine/erp/orders}
audit: {record_hash: true}
target: {path: /lake/silver/erp/orders, mode: merge, compression: zstd}
engine_options:
  duckdb: {threads: 2, memory_limit: 1GB}
```

What happens to a few bronze rows:

| bronze row | result |
|------------|--------|
| `NumPedido=" 1"`, `VlrTotal="1.234,50"`, `DtPedido="19/12/2026 08:30:00"`, `Pago="S"` | silver: `order_id=1`, `amount=1234.50`, `ordered_at=2026-12-19T08:30:00Z`, `is_paid=true` |
| two rows with `NumPedido="2"` | the one with the latest `ordered_at` stays (`rows_deduplicated`) |
| `NumPedido="x"` | quarantined, `_rejection_reason = "cast_failed:order_id; not_null:order_id"` |
| `Cliente=""` | `customer = 'unknown'` (empty → NULL → default) |

### Daily slice of a partitioned bronze, partitioned silver

```yaml
version: 1
source:
  path: s3://acme-lake-bronze/sales/orders
  where: "ingest_date = '{{ ds }}'"          # bronze partition column, read as a string
transform:
  snake_case: true
  cast: {ingest_date: date, order_id: bigint, total: "decimal(12,2)"}
quality:
  rules:
    - {type: accepted_values, column: status, values: [new, paid, shipped, cancelled], action: drop}
    - {type: regex, column: email, pattern: '^[^@ ]+@[^@ ]+[.][a-z]{2,}$', action: warn}
target:
  path: s3://acme-lake-silver/sales/orders
  mode: overwrite_partitions                 # replaces only the ingest_date partitions of this run
  partition_by: [ingest_date]
```

## CLI

```
duckdb-silver --job FILE          # YAML or JSON
duckdb-silver --job-json TEXT
duckdb-silver --version
```

| exit | status | when |
|------|--------|------|
| 0 | `ok` | success |
| 1 | `failed` | a quality gate (rule with `action: fail`, `max_rejected_rows`, `max_rejected_ratio`); nothing written |
| 1 | `error` | runtime failure: I/O, missing column, unsupported cast, SQL error in a filter |
| 2 | `invalid` | invalid job (unknown key, wrong type, inconsistent options), before any I/O |

Logs go to stderr; the last stdout line is always the JSON result (see the spec for every
field). `python -m silver_duckdb` is the same CLI.

## engine_options.duckdb

Validated strictly (unknown keys → exit 2); the `spark` and `rust` entries are ignored.

| key | type | default | meaning |
|-----|------|---------|---------|
| `threads` | int ≥ 1 | all CPUs | DuckDB worker threads; set to the pod's CPU limit |
| `memory_limit` | string | 80% of RAM | e.g. `1GB`; set to ~75% of the pod memory limit |
| `temp_directory` | string | `.tmp` in the working dir | where DuckDB spills (use an `emptyDir`, e.g. `/tmp/duckdb`) |
| `max_rows_per_file` | int ≥ 1 | unlimited | split output files (per partition) |
| `row_group_size` | int ≥ 1 | pyarrow default (1 Mi rows) | Parquet row group size |

## Types and casts

The full rules are in the [spec](../../SILVER_JOB_SPEC.md#types-and-casts); in short:

| type | Arrow/Parquet | accepted strings (whitespace ignored) |
|------|---------------|---------------------------------------|
| `string` | utf8 | anything |
| `int` / `bigint` | int32 / int64 | `[+-]digits` within range (`42.0`, `1e3` fail) |
| `double` | float64 | decimal or scientific notation; `NaN`/`inf`/overflow fail |
| `decimal(p,s)` | decimal128 | plain decimal, rounded half away from zero; overflow fails |
| `boolean` | bool | `true/t/yes/y/1`, `false/f/no/n/0` or your `true_values` / `false_values` |
| `date` | date32 | `YYYY-MM-DD` or `format` |
| `timestamp` | timestamp(µs, UTC) | ISO 8601 with optional zone, or `format` (`%Y %m %d %H %M %S %f %z`) |

The grammars are applied with regular expressions before DuckDB converts the value, so
DuckDB's own lenient casts (it rounds `42.7` to an int, accepts `nan`, `24:00:00`...)
never leak into the result: the same strings pass on every engine. A failed cast is never
silently dropped: it is a `cast_failed:<column>` violation handled by
`quality.on_cast_error` (`fail` by default, `drop`, `quarantine`, or `null`).

Uncast columns keep their bronze type, except timestamps (→ µs UTC) and strings (→ plain
utf8). `double → string` is refused (exit 1): cast to `decimal(p,s)` instead.

## Quality rules

| rule | violated when | default name |
|------|---------------|--------------|
| `not_null` (`columns`) | a column is NULL (one rule per column) | `not_null:<col>` |
| `unique` (`columns`) | another output row has the same values (after dedup; NULL keys ignored) | `unique:<a,b>` |
| `accepted_values` (`column`, `values`) | value not in the list | `accepted_values:<col>` |
| `range` (`column`, `min`, `max`, `inclusive`) | out of bounds | `range:<col>` |
| `regex` (`column`, `pattern`) | no match (search; anchor with `^…$`) | `regex:<col>` |
| `expression` (`name`, `expression`) | the SQL is FALSE | the name |

Actions: `fail` (stop, write nothing), `quarantine` (write the row with
`_rejection_reason` to `quality.quarantine.path`), `drop`, `warn`. The most severe action of
a row wins. `max_rejected_rows` / `max_rejected_ratio` (of `rows_in`) fail the job when
exceeded. Every rule except `not_null` passes on NULL.

`quality.results` keeps what every rule found in every run, also of a job that its gate stopped:
one small Parquet file per run ([Stored results](../../SILVER_JOB_SPEC.md#stored-results)).
`run_log` keeps the job and the result line instead ([Run log](../../SILVER_JOB_SPEC.md#run-log)).

## Write modes and the cost of merge

| mode | effect |
|------|--------|
| `overwrite` (default) | new files are written first, then the previous files are deleted |
| `overwrite_partitions` | same, but only in the partitions this run writes |
| `append` | new uniquely named files; nothing deleted |
| `error_if_exists` | fails if the target has any file |
| `merge` | upsert by `merge_keys` (default `deduplicate.keys`): existing ∪ incoming, newest by `deduplicate.order_by` (default `_ingested_at`) wins, incoming wins ties |

**Merge rewrites the whole silver table on every run** (plain Parquet has no in-place
update): cost O(table), not O(batch). It is fine for small/medium tables loaded daily; for
big or hot tables (frequent updates, deletes) use the CDC pipeline in `cdc/`, which writes
a table format. Existing rows keep their `_silver_processed_at`, so it stays meaningful.

Files are named `part-<5 digits>-<run uuid>.parquet`; partition values are percent-encoded
(`a/b` → `a%2Fb`), NULL and `''` become `__HIVE_DEFAULT_PARTITION__`.

## S3 and MinIO

```yaml
source:
  path: s3://lake/bronze/sales/orders
  s3: {endpoint_url: "http://minio:9000", allow_http: true, region: us-east-1}
target:
  path: s3://lake/silver/sales/orders
  s3: {endpoint_url: "http://minio:9000", allow_http: true}   # also used for the quarantine
```

Credentials are never in the job: the AWS default credential chain of the AWS C++ SDK
(inside pyarrow) reads `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` /
`AWS_SESSION_TOKEN`, web identity (`AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE`, i.e.
IRSA on EKS), profiles, and the instance/container role. Region: `s3.region`, else
`AWS_REGION` / `AWS_DEFAULT_REGION`, else `us-east-1`. Custom endpoints use path-style
addressing.

## Why pyarrow for I/O

DuckDB reads S3 through its `httpfs` extension, which it normally downloads at run time
from extensions.duckdb.org; that host is not reachable from this repository's sandbox and
"no downloads at run time" is a rule for every image. The PyPI wheels
(`duckdb-extension-httpfs`, used by the bronze processor) would work, but they pin DuckDB
to an exact version and only cover I/O that silver does not need DuckDB for. So this
engine does **all I/O with `pyarrow.fs`** (local and S3 with one code path, S3 client
compiled in, AWS default credential chain) and uses DuckDB purely for compute: bronze is
exposed to DuckDB as a lazily scanned Arrow dataset (projection and `source.where` are
pushed down), and results stream back as Arrow record batches into pyarrow's Parquet
writer. Consequences: no DuckDB extension at all, and the image never downloads anything.

## Performance

- bronze is scanned once into a DuckDB temporary table; everything else (counts, rules,
  dedup, merge, quarantine) reads that table. Size `memory_limit` for roughly 2× the
  curated data, or give it a `temp_directory` to spill.
- `source.where` on partition columns prunes whole directories.
- Date/number parsing is regex-based (exact, portable semantics); it costs a few hundred
  nanoseconds per value: millions of rows per minute per core.
- `merge` reads and rewrites the full target. Partitioning a merged table does not reduce
  that cost; it only organises the files.
- Outputs are streamed to S3 with multipart uploads; partitioned writes sort by the
  partition columns first.

## Airflow

A bronze task upstream of the silver task, in a DAG factory pipeline
(`airflow/dags/domains/<domain>/<pipeline>.yaml`):

```yaml
tasks:
  - task_id: bronze_orders
    operator: kubernetes_pod
    image: duckdb-bronze:1.0.0
    service_account_name: bronze-runner
    arguments: ["--job-json", '{"version": 1, "source": {"type": "postgres", "host": "erp-db",
      "database": "erp", "user": "reader", "password_env": "SOURCE_DB_PASSWORD", "table": "public.orders"},
      "target": {"path": "s3://acme-lake-bronze/erp/orders/ingest_date={{ ds }}"}}']
    secrets:
      - {secret: erp-db, key: password, env: SOURCE_DB_PASSWORD}

  - task_id: silver_orders
    operator: kubernetes_pod
    upstream: bronze_orders
    image: duckdb-silver:1.0.0          # the registry is prepended by the DAG factory
    service_account_name: silver-runner # IRSA role: read bronze, write silver + quarantine
    arguments:
      - --job-json
      - '{"version": 1,
          "source": {"path": "s3://acme-lake-bronze/erp/orders", "where": "ingest_date = ''{{ ds }}''"},
          "transform": {"snake_case": true, "cast": {"order_id": "bigint", "ingest_date": "date"}},
          "deduplicate": {"keys": ["order_id"]},
          "quality": {"on_cast_error": "quarantine",
                      "quarantine": {"path": "s3://acme-lake-silver/_quarantine/erp/orders"}},
          "target": {"path": "s3://acme-lake-silver/erp/orders", "mode": "merge"},
          "engine_options": {"duckdb": {"threads": 1, "memory_limit": "768MB", "temp_directory": "/tmp/duckdb"}}}'
    env_from:
      - {secret: lake-s3-credentials, optional: true}   # local MinIO keys only
    volumes:
      - {name: spill, mount_path: /tmp/duckdb, host_path: /tmp/duckdb-spill}  # or an emptyDir
    resources:
      requests: {cpu: 500m, memory: 512Mi}
      limits: {cpu: "1", memory: 1Gi}
    execution_timeout: 1h
```

Long jobs are easier to read as files: mount a ConfigMap and pass `--job /jobs/orders.yaml`.
A quality gate failure exits 1, so the task fails and retries follow the DAG's
`retries`; set `retries: 0` on silver tasks whose failures are data problems.

## Deployment requirements

| Item | Value |
|------|-------|
| Image | `<registry>/duckdb-silver:<tag>` (about 515 MB: Python 3.12 slim, duckdb 2.0.1, pyarrow 26); no extension, no download at run time |
| Runs as | a one-off Kubernetes pod per job (started by Airflow); exits when done |
| User | non-root, uid 10001; writable `/tmp/duckdb` for spills |
| Ports | none (outbound HTTPS to S3 only) |
| Entrypoint | `duckdb-silver`; arguments `--job <file>` or `--job-json <json>` |
| Env (required) | none |
| Env (optional) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` (MinIO / CI only), `AWS_REGION` / `AWS_DEFAULT_REGION`, `AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE` (injected by IRSA), `AWS_EC2_METADATA_DISABLED=true` off-cloud to skip the metadata lookup |
| Secrets | none in the cloud (IRSA); S3 keys as env vars only for local MinIO |
| Volumes | optional: an `emptyDir` for `temp_directory` (large dedups/merges); a ConfigMap for job files |
| Filesystem | writes only to target, quarantine, results, run log, and `temp_directory` |
| S3 settings from env | for `s3://` paths, job `s3` keys win; unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (`true`/`false`); see the spec's "S3 settings from the environment" |

Sizing (`threads` = CPU limit, `memory_limit` ≈ 75% of the memory limit):

| Job | Bronze rows per run | CPU request / limit | Memory request / limit | Notes |
|-----|---------------------|---------------------|------------------------|-------|
| small | < 1 M | 250m / 500m | 256Mi / 512Mi | |
| medium | 1–20 M | 500m / 1 | 1Gi / 2Gi | `temp_directory` on an `emptyDir` |
| large | 20–100 M | 2 / 4 | 4Gi / 8Gi | `emptyDir` ≥ 2× the curated data; beyond this use Spark |

For `merge`, count the rows of the whole silver table, not just the batch.

S3 permissions (IAM policy of the pod's role):

| Prefix | Actions | Why |
|--------|---------|-----|
| bucket of each prefix | `s3:ListBucket` (condition `s3:prefix` = the prefixes below) | list bronze files, existing silver/quarantine files |
| bronze `<bucket>/<bronze prefix>/*` | `s3:GetObject` | read bronze (read-only) |
| silver `<bucket>/<silver prefix>/*` | `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload`, `s3:DeleteObject` | write new files; read existing rows (merge); delete replaced files (overwrite/merge) |
| quarantine `<bucket>/<quarantine prefix>/*` | `s3:PutObject`, `s3:AbortMultipartUpload` (+ `s3:DeleteObject`, `s3:GetObject` with `mode: overwrite`) | write rejected rows |
| results `<bucket>/<results prefix>/*` | `s3:PutObject` | one file per run; without the permission the job fails |
| run log `<bucket>/<run_log prefix>/*` | `s3:PutObject` | one file per run; without the permission the job warns and succeeds |

Kubernetes: give the pod a service account annotated for IRSA
(`eks.amazonaws.com/role-arn`); no static keys. Use `activeDeadlineSeconds` /
`execution_timeout`; the process is single-pod and stateless, so a retry simply re-runs the
job (overwrite and merge are idempotent; append is not).

## Development

```bash
make lint               # ruff check, ruff format --check, mypy, flake8 complexity (docs/code-style.md)
make test-unit          # every step, cast and rule on small local data; no S3, no Docker, no network
make test-integration   # S3 (TEST_S3_ENDPOINT, else moto on port 9104), the CLI as a process, and the image end-to-end if built
make image              # duckdb-silver:dev  (IMAGE_REGISTRY, IMAGE_TAG, DOCKER_BUILD_ARGS)
make test-image         # the built image end-to-end; fails if it is not built (CI runs it in the image job)
make smoke              # the image starts (--version)
make clean
```

Behind a TLS-intercepting proxy, build with the proxy CA as a BuildKit secret (never stored
in a layer):

```bash
make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/path/ca.crt"
```

In CI, `TEST_S3_ENDPOINT` points to the MinIO service container and `AWS_ACCESS_KEY_ID` /
`AWS_SECRET_ACCESS_KEY` hold its keys (see [docs/component-contract.md](../../../docs/component-contract.md)).

## Troubleshooting

| symptom | cause / fix |
|---------|-------------|
| exit 2 `unknown key(s) ...` | typo in the job; the message has the key path |
| exit 1 `column(s) X not found` | `select`/`rename` use **bronze** names, everything else **silver** names (after rename/snake_case) |
| exit 1 `cast_failed:<col> (action fail)` | bad values and the default `on_cast_error: fail`; use `quarantine` to inspect them |
| exit 1 `cannot cast double to string` | cast to `decimal(p,s)` instead |
| exit 1 `DuckDB: Binder Error` in a filter | the expression uses a bronze name or non-portable SQL; see the spec's portable subset |
| exit 1 `merge: existing silver columns ... differ` | the job's output changed; run once with `mode: overwrite` (or migrate the table) |
| S3 `AWS Error ACCESS_DENIED` | the role lacks one of the actions above; `ListBucket` needs the bucket ARN, not `/*` |
| S3 calls hang outside AWS | set `AWS_EC2_METADATA_DISABLED=true` |
| out of memory | lower `threads`, set `memory_limit` and `temp_directory` |
| `YAML yes/no` became booleans | quote them in `true_values` / `null_values` |
