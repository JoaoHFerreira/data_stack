# Spark silver processor

`spark-silver` turns a **bronze** Parquet dataset (a raw copy of a source table, written
by any `*-bronze` processor) into a **silver** dataset: renamed, cleaned, typed, filtered,
deduplicated and validated, with lineage and audit columns. It implements the shared,
engine-independent contract [`processors/SILVER_JOB_SPEC.md`](../../SILVER_JOB_SPEC.md),
like [`processors/duckdb/silver`](../../duckdb/silver/README.md): the same job file runs on
either engine and gives the same rows (same types, same `_record_hash`, same counts).

Spark runs in **local mode inside one pod** (`local[N]`, no cluster, no UI). Airflow only
orchestrates: a `kubernetes_pod` task starts this image with a job.

```mermaid
flowchart LR
  subgraph lake[Lake: local disk or S3]
    B[(bronze/&lt;domain&gt;/&lt;table&gt;)]
    S[(silver/&lt;domain&gt;/&lt;table&gt;)]
    Q[(quarantine/&lt;domain&gt;/&lt;table&gt;)]
  end
  A[Airflow DAG factory<br/>kubernetes_pod] -->|--job / --job-json| P[spark-silver pod<br/>PySpark local mode]
  B --> P
  P --> S
  P -->|rejected rows + _rejection_reason| Q
```

## Contents

[When to use Spark](#when-to-use-spark) · [Curation pipeline](#curation-pipeline) ·
[Quick start](#quick-start) · [CLI](#cli) · [engine_options.spark](#engine_optionsspark) ·
[Types, rules, modes](#types-rules-and-modes) · [How it works on Spark](#how-it-works-on-spark) ·
[S3 and MinIO](#s3-and-minio) · [Airflow](#airflow) ·
[Deployment requirements](#deployment-requirements) · [Development](#development) ·
[Troubleshooting](#troubleshooting)

## When to use Spark

| engine | good for | footprint |
|--------|----------|-----------|
| `duckdb-silver` | small and medium tables (up to tens of millions of rows per run) | ~0.5 GB image, starts in < 1 s |
| **`spark-silver`** | large tables, wide dedups/merges that must spill, teams already on Spark | 2.6 GB image (JRE + PySpark), JVM start ~5-10 s |
| `rust-silver` | many small jobs, fastest start; holds the data in memory | 178 MB image, starts in milliseconds |

The job file is the same; only `engine_options` differ (each engine ignores the others').

## Curation pipeline

Every step is optional and declarative; they always run in this order (see the
[spec](../../SILVER_JOB_SPEC.md#pipeline) for the details of each):

```mermaid
flowchart TD
  R["1 read bronze<br/>(source.where, hive partitions as strings)"] --> S["2 select / exclude → rename → snake_case"]
  S --> C["3 trim → null_values → empty_to_null → lowercase / uppercase"]
  C --> T["4 cast to target types<br/>(failures flagged, value NULL)"]
  T --> D["5 defaults for NULLs"]
  D --> F["6 filters<br/>(rows with cast failures are never filtered)"]
  F --> Q1["7 row rules + cast failures<br/>→ warn / drop / quarantine / fail"]
  Q1 --> DD["8 deduplicate by keys"]
  DD --> Q2["9 unique rules"]
  Q2 --> G["10 gates: fail rules, max_rejected_rows / ratio"]
  G --> A["11 audit: _silver_processed_at, _record_hash"]
  A --> W["write silver (overwrite / overwrite_partitions / append / merge / error_if_exists)<br/>+ quarantine"]
```

Always `rows_in = rows_filtered + rows_deduplicated + rows_rejected + rows_out`.

## Quick start

```bash
cd processors/spark/silver
make venv jars                                   # Python 3.12 venv + hadoop-aws jars (sha256-pinned)
SPARK_SILVER_JARS=$PWD/.jars .venv/bin/spark-silver --job examples/orders.yaml   # edit the /lake/ paths first
```

A JRE 17+ must be on the PATH (or `JAVA_HOME`) for local runs; the image ships Temurin 21.

With the image (`make image` first):

```bash
docker run --rm -v "$PWD/lake:/lake" spark-silver:dev --job-json '{
  "version": 1,
  "source": {"path": "/lake/bronze/crm/customers"},
  "transform": {"snake_case": true, "trim": true, "empty_to_null": true,
                "cast": {"customer_id": "bigint", "signup_date": "date"}},
  "deduplicate": {"keys": ["customer_id"]},
  "target": {"path": "/lake/silver/crm/customers"},
  "engine_options": {"spark": {"cores": 2, "driver_memory": "1g"}}}'
```

The last stdout line is the result (logs are on stderr):

```json
{"status": "ok", "engine": "spark", "layer": "silver", "mode": "overwrite", "rows_in": 7,
 "rows_filtered": 0, "rows_deduplicated": 1, "rows_rejected": 4, "rows_quarantined": 4, "rows_out": 2,
 "quality": [{"rule": "cast_failed:order_id", "action": "quarantine", "violations": 1}, ...],
 "rows_total": 2, "files": ["is_paid=true/part-00000-<run uuid>.parquet"],
 "run_id": "<run uuid>", "columns": [{"name": "order_id", "type": "bigint", "source": "NumPedido"}, ...], ...}
```

[`examples/orders.yaml`](examples/orders.yaml) is a complete job (Portuguese column names,
`1.234,50` numbers, `dd/mm/yyyy` dates, `S`/`N` booleans, duplicates, quarantine, merge);
the [DuckDB README](../../duckdb/silver/README.md#job-examples) walks through it row by row,
and the result is identical here.

## CLI

```
spark-silver --job FILE          # YAML or JSON
spark-silver --job-json TEXT
spark-silver --version
```

| exit | status | when |
|------|--------|------|
| 0 | `ok` | success |
| 1 | `failed` | a quality gate (rule with `action: fail`, `max_rejected_rows`, `max_rejected_ratio`); nothing written |
| 1 | `error` | runtime failure: I/O, missing column, unsupported cast, Spark SQL error in a filter |
| 2 | `invalid` | invalid job (unknown key, wrong type, inconsistent options), before the JVM starts |

`python -m silver_spark` is the same CLI. Invalid jobs are rejected before Spark starts,
so they fail in well under a second.

## engine_options.spark

Validated strictly (unknown keys → exit 2); the `duckdb` and `rust` entries are ignored.

| key | type | default | meaning |
|-----|------|---------|---------|
| `cores` | int ≥ 1 | all CPUs (`local[*]`) | `local[N]`; set to the pod's CPU limit |
| `driver_memory` | string | `1g` | JVM heap (`spark.driver.memory`); about 60-70% of the pod memory limit |
| `shuffle_partitions` | int ≥ 1 | Spark default (200, coalesced by AQE) | `spark.sql.shuffle.partitions`; 2-4× `cores` is plenty in local mode |
| `output_files` | int ≥ 1 | 1 file (unpartitioned) / 1 file per partition | number of write tasks; raise it for big outputs |
| `max_rows_per_file` | int ≥ 1 | unlimited | `maxRecordsPerFile`: split output files |
| `conf` | map string → string | `{}` | any other Spark setting, applied last (wins over everything above) |

## Types, rules and modes

Identical to the spec and to DuckDB silver: the type table and cast grammars, quality rule
types and actions, write modes (including the cost of `merge`, which rewrites the whole
table), file names `part-<5 digits>-<run uuid>.parquet`, percent-encoded partition
directories and `__HIVE_DEFAULT_PARTITION__`. See
[SILVER_JOB_SPEC.md](../../SILVER_JOB_SPEC.md) and the
[DuckDB README](../../duckdb/silver/README.md#types-and-casts) for the user-level tables.

Known Spark-specific behaviour (all inside the spec's documented engine differences):

- `double → decimal(p,s)`: Spark rounds the shortest decimal form (`1.005` → `1.01`), DuckDB
  the binary value (`1.00`). Keep decimals as strings or decimals in bronze.
- Every output column is nullable (Parquet `OPTIONAL`), as on DuckDB, even when a default
  makes Spark think it cannot be NULL.
- Nanosecond timestamps (`INT64 TIMESTAMP(NANOS)`, pandas/pyarrow default), which Spark
  refuses (`PARQUET_TYPE_ILLEGAL`), are read with `spark.sql.legacy.parquet.nanosAsLong` and
  converted to `timestamp(µs, UTC)` with exact integer arithmetic (nearest microsecond, halves
  away from zero, as DuckDB). The bronze footers are read through parquet-hadoop to find these columns.
- Unsigned integers (`UINT_8..UINT_64`), which Spark reads as int16/int32/int64/decimal(20,0),
  keep their bronze type when not cast: the staged output files that carry them are copied to
  local disk, rewritten with pyarrow (row group by row group, same codec, values unchanged) and
  copied back before the commit. Only such jobs pay for the extra pass.
- `_record_hash` of subnormal doubles: Java `%e` pads `Double.toString` digits (`4.9e-324`),
  so subnormals take the exact decimal expansion (`scala.math.BigDecimal.exact` via `reflect`)
  rounded in SQL; the text is the spec's first of 15/16/17 digits that round-trips, like
  DuckDB/Rust.
- Regex rules (`regex`, `rlike` grammars) use Java regex; the spec's subset (`[0-9]`, no
  `\d`) behaves the same.

## How it works on Spark

- **Same plan, Spark SQL**: `spec.py`, `plan.py`, `naming.py` and `silver_types.py` are copies
  of the DuckDB engine's engine-neutral modules (unchanged); `sqlgen.py` emits Spark SQL for
  each step and `pipeline.py` runs it over temporary views.
- **Bronze is read once**: the staged, evaluated, deduplicated and final views are
  persisted (`MEMORY_AND_DISK`); counts, quarantine and merge read the persisted data.
- **Exact cast semantics**: the session runs with `spark.sql.ansi.enabled=false` (casts
  give NULL instead of errors) and every string cast is gated by the spec's regex grammar
  first, so Spark's lenient parsing (`2026-1-1` as a date, `' 42 '`, `24:00`) never leaks.
- **Case-sensitive names** (`spark.sql.caseSensitive=true`): `Name` and `name` are two columns, as the spec says.
- **Portable SQL bridge**: job SQL (`source.where`, `filters`, `expression` rules) is passed
  to Spark with two rewrites so the portable subset means the same as on DuckDB: a
  backslash inside a string literal is an ordinary character, and `CAST(x AS VARCHAR)`
  becomes `CAST(x AS STRING)`.
- **Reading**: only `*.parquet` files, skipping any path part that starts with `_` or `.`;
  schema union with `mergeSchema` in the spec's column order (first file's columns, then
  extra columns alphabetically, then partition columns); partition values as strings.
- **Writing**: Spark writes into a hidden staging prefix `<target>/_silver_tmp_<run id>/`;
  the files are then renamed (Hadoop FileSystem API) to their final names in the same
  partition directories, and only after the target, the quarantine and the
  [Stored results](../../SILVER_JOB_SPEC.md#stored-results) are complete are the replaced files deleted. A failure deletes the run's new files and the staging prefix.
  Readers ignore `_`-prefixed paths, so a process killed mid-run leaves at most an ignored
  `_silver_tmp_*` folder (each run has its own id; delete such folders when no job runs).
- **Local disk**: Hadoop's `RawLocalFileSystem` (no `.crc` side files). With S3 the
  checksummed local filesystem stays (S3A buffers uploads on local disk).

## S3 and MinIO

```yaml
source:
  path: s3://lake/bronze/sales/orders
  s3: {endpoint_url: "http://minio:9000", allow_http: true, region: us-east-1}
target:
  path: s3://lake/silver/sales/orders
  s3: {endpoint_url: "http://minio:9000", allow_http: true}   # also used for the quarantine
```

`s3://` paths are read and written with Hadoop S3A (`hadoop-aws` 3.4.2 + AWS SDK v2 bundle
2.61.4, pinned by sha256 in [`jars.lock`](jars.lock) and baked into the image). Settings
are **per bucket** (`fs.s3a.bucket.<bucket>.*`), so source and target may use different
endpoints or regions; one bucket used with two different `s3` blocks is refused (exit 1).
Custom endpoints use path-style addressing; `http://` endpoints turn SSL off for that bucket.

Credentials are never in the job: S3A uses the AWS SDK v2 `DefaultCredentialsProvider`
(`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN`, web identity =
IRSA, EKS Pod Identity / container credentials, profiles, instance role). Region:
`s3.region`, else `AWS_REGION` / `AWS_DEFAULT_REGION`, else `us-east-1`.

Renames on S3 are copies + deletes (S3 has no rename): the write costs one extra copy of
the run's output; bronze is never copied.

## Airflow

A silver task after a bronze task in a DAG factory pipeline
(`airflow/dags/domains/<domain>/<pipeline>.yaml`):

```yaml
tasks:
  - task_id: silver_orders
    operator: kubernetes_pod
    upstream: bronze_orders
    image: spark-silver:1.0.0            # the registry is prepended by the DAG factory
    service_account_name: silver-runner  # IRSA role: read bronze, write silver + quarantine
    arguments: ["--job", "/jobs/orders.yaml"]
    volumes:
      - {name: jobs, mount_path: /jobs, config_map: silver-jobs-erp}
      - {name: scratch, mount_path: /tmp, empty_dir: {}}     # Spark spill + S3A upload buffers
    resources:
      requests: {cpu: "2", memory: 3Gi}
      limits: {cpu: "2", memory: 3Gi}
    execution_timeout: 2h
```

with `engine_options: {spark: {cores: 2, driver_memory: 2g, shuffle_partitions: 8}}` in
the job. A quality gate failure exits 1, so the task fails; set `retries: 0` on silver
tasks whose failures are data problems.

## Deployment requirements

| Item | Value |
|------|-------|
| Image | `<registry>/spark-silver:<tag>` (about 2.6 GB: Python 3.12 slim bookworm, Temurin JRE 21, PySpark 4.1.4, hadoop-aws jars); nothing is downloaded at run time |
| Runs as | a one-off Kubernetes pod per job (started by Airflow); exits when done |
| User | non-root, uid 10001, home `/home/silver` |
| Ports | none exposed. The driver binds `127.0.0.1` only (ephemeral ports inside the pod); outbound HTTPS to S3 only |
| Entrypoint | `spark-silver`; arguments `--job <file>` or `--job-json <json>` |
| Env (set by the image) | `JAVA_HOME`, `SPARK_SILVER_JARS=/opt/spark-silver/jars`, `PYSPARK_PYTHON` |
| Env (optional) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` (MinIO / CI only), `AWS_REGION` / `AWS_DEFAULT_REGION`, `AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE` (injected by IRSA), `AWS_EC2_METADATA_DISABLED=true` off-cloud |
| Secrets | none in the cloud (IRSA); S3 keys as env vars only for local MinIO |
| Volumes | `/tmp` writable (an `emptyDir`; Spark spill, shuffle files, S3A upload buffers; size ≥ 2× the curated data for large jobs); optional ConfigMap for job files |
| Filesystem | writes only to run log, results, target, quarantine (incl. their `_silver_tmp_<run id>/` staging prefix) and `/tmp` |
| S3 settings from env | for `s3://` paths, job `s3` keys win; unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (`true`/`false`); see the spec's "S3 settings from the environment" |

Sizing: `cores` = CPU limit, `driver_memory` ≈ 60-70% of the memory limit (the rest is
JVM off-heap, Python and the page cache):

| Job | Bronze rows per run | CPU request / limit | Memory request / limit | engine_options.spark |
|-----|---------------------|---------------------|------------------------|----------------------|
| small | < 5 M | 1 / 2 | 2Gi / 2Gi | `{cores: 2, driver_memory: 1g, shuffle_partitions: 4}` |
| medium | 5-50 M | 2 / 4 | 4Gi / 6Gi | `{cores: 4, driver_memory: 4g, shuffle_partitions: 16, output_files: 4}` |
| large | 50-500 M | 8 / 8 | 16Gi / 16Gi | `{cores: 8, driver_memory: 10g, shuffle_partitions: 64, output_files: 16}`, `emptyDir` ≥ 2× data |

For `merge`, count the rows of the whole silver table, not just the batch. Beyond one
pod's size, this image is the wrong tool (it runs Spark in local mode by design).

S3 permissions (IAM policy of the pod's role):

| Prefix | Actions | Why |
|--------|---------|-----|
| bucket of each prefix | `s3:ListBucket` (condition `s3:prefix` = the prefixes below) | list bronze files, existing silver/quarantine files, staging prefix |
| bronze `<bucket>/<bronze prefix>/*` | `s3:GetObject` | read bronze (read-only) |
| silver `<bucket>/<silver prefix>/*` | `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts` | stage, rename (copy + delete), read existing rows (merge), delete replaced files |
| quarantine `<bucket>/<quarantine prefix>/*` | `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:AbortMultipartUpload` | same staging/rename pattern for rejected rows |
| results `<bucket>/<results prefix>/*` | `s3:GetObject`, `s3:PutObject` | one file per run, written in place; without the permission the job fails |
| run log `<bucket>/<run_log prefix>/*` | `s3:PutObject` | one file per run; without the permission the job warns and succeeds |

`s3:ListBucketMultipartUploads` on the silver/quarantine buckets lets S3A clean up
interrupted uploads; it is optional.

Kubernetes notes: a service account annotated for IRSA (`eks.amazonaws.com/role-arn`), no
static keys; `readOnlyRootFilesystem: true` should work with `/tmp` as an `emptyDir` (Spark writes only there and to the lake; not yet tested on a cluster); set
requests = limits for the memory (the JVM sizes itself from `driver_memory`, not from the
cgroup); use `activeDeadlineSeconds` / `execution_timeout`. The process is single-pod and
stateless, so a retry simply re-runs the job (overwrite and merge are idempotent; append is
not).

## Development

```bash
make venv jars          # venv (VENV=.venv) with dev deps + the project (editable); jars into JARS_DIR=.jars
make lint               # ruff check, ruff format --check, mypy, flake8 complexity (docs/code-style.md)
make test-unit          # spec, types, naming, generated SQL, Spark settings, file layout; no JVM, no S3, no Docker
make test-integration   # on a local JVM: every cast, every pipeline step/mode (DuckDB's suite, ported),
                        # S3 via TEST_S3_ENDPOINT (unset: own moto on 127.0.0.1:9104), the CLI as a process
make image              # spark-silver:dev  (IMAGE_REGISTRY, IMAGE_TAG, DOCKER_BUILD_ARGS, BUILD_CA)
make test-image         # the built image end-to-end: local disk and S3 (moto or TEST_S3_ENDPOINT)
make smoke              # the image starts (--version)
make clean
```

`VENV` and `JARS_DIR` may point outside the folder (`make test-unit VENV=/tmp/ss-venv`).
Behind a TLS-intercepting proxy, pass its CA as a BuildKit secret (never stored in a layer):

```bash
make image BUILD_CA=/path/ca.crt DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY"
```

In CI, `TEST_S3_ENDPOINT` points to the MinIO service container and `AWS_ACCESS_KEY_ID` /
`AWS_SECRET_ACCESS_KEY` hold its keys (see [docs/component-contract.md](../../../docs/component-contract.md)).

## Troubleshooting

| symptom | cause / fix |
|---------|-------------|
| exit 2 `unknown key(s) ...` | typo in the job; the message has the key path |
| exit 1 `column(s) X not found` | `select`/`rename` use **bronze** names, everything else **silver** names |
| exit 1 `cast_failed:<col> (action fail)` | bad values and the default `on_cast_error: fail`; use `quarantine` to inspect them |
| exit 1 `Spark: [UNRESOLVED_COLUMN...]` in a filter | the expression uses a bronze name or non-portable SQL |
| exit 1 `no jars in /opt/spark-silver/jars` | S3 job without hadoop-aws: run `make jars` and set `SPARK_SILVER_JARS` |
| exit 1 `bucket X is used by source and target with different s3 options` | one bucket, one endpoint/region: make the two `s3` blocks equal |
| exit 1 `merge: existing silver columns ... differ` | the job's output changed; run once with `mode: overwrite` |
| `java.lang.OutOfMemoryError` | raise the pod memory and `driver_memory` together, lower `cores`, raise `shuffle_partitions` |
| S3 `AccessDenied` | the role lacks one of the actions above; `ListBucket` needs the bucket ARN |
| `JAVA_HOME is not set` (local runs) | install a JRE 17+ or use the image |
| a `_silver_tmp_*` folder in the target | a run crashed; readers ignore it, delete it when no job runs |
