# Rust silver processor

`rust-silver` turns a **bronze** Parquet dataset (a raw copy of a source table, written by
any `*-bronze` processor) into a **silver** dataset: renamed, cleaned, typed, filtered,
deduplicated and validated, with lineage and audit columns. It implements the shared,
engine-independent contract [`processors/SILVER_JOB_SPEC.md`](../../SILVER_JOB_SPEC.md),
like [`processors/duckdb/silver`](../../duckdb/silver/README.md) and
[`processors/spark/silver`](../../spark/silver/README.md): the same job file runs on any of
the three engines and gives the same rows (same Parquet logical types, same
`_record_hash`, same counts and `quality` entries).

It is one static-ish binary (Arrow, Parquet, object_store, DataFusion's SQL expressions)
in a distroless image of about 180 MB that starts in milliseconds. Airflow only
orchestrates: a `kubernetes_pod` task starts this image with a job.

```mermaid
flowchart LR
  subgraph lake[Lake: local disk or S3]
    B[(bronze/&lt;domain&gt;/&lt;table&gt;)]
    S[(silver/&lt;domain&gt;/&lt;table&gt;)]
    Q[(quarantine/&lt;domain&gt;/&lt;table&gt;)]
  end
  A[Airflow DAG factory<br/>kubernetes_pod] -->|--job / --job-json| P[rust-silver pod<br/>Arrow + DataFusion exprs]
  B --> P
  P --> S
  P -->|rejected rows + _rejection_reason| Q
```

## Contents

[When to use Rust](#when-to-use-rust) · [Curation pipeline](#curation-pipeline) ·
[Quick start](#quick-start) · [CLI](#cli) · [engine_options.rust](#engine_optionsrust) ·
[Types, rules, modes](#types-rules-and-modes) · [How it works](#how-it-works) ·
[Why DataFusion for SQL only](#why-datafusion-for-sql-only) · [S3 and MinIO](#s3-and-minio) ·
[Airflow](#airflow) · [Deployment requirements](#deployment-requirements) ·
[Development](#development) · [Differences and limits](#differences-and-limits) ·
[Troubleshooting](#troubleshooting)

## When to use Rust

| engine | pick it when |
|--------|--------------|
| **rust** (this) | small and medium tables (up to a few GB of bronze per run): smallest image (~180 MB vs 515 MB / 2.6 GB), no JVM/Python, fast start, low memory overhead |
| duckdb | the run does not fit in memory (DuckDB spills to disk), or you want SQL debugging with DuckDB |
| spark | very large batches in one pod, or teams that already run Spark |

The curated rows are held in memory as Arrow arrays between the steps (see
[Deployment requirements](#deployment-requirements) for sizing). Nothing spills to disk.

## Curation pipeline

The steps of the spec, in its fixed order:

```mermaid
flowchart LR
  R[read bronze<br/>source.where] --> S[select / exclude<br/>rename / snake_case]
  S --> C[trim · null_values<br/>empty_to_null<br/>lowercase · uppercase]
  C --> T[cast<br/>flag cast failures]
  T --> D[defaults]
  D --> F[filters]
  F --> Q1[row rules<br/>+ cast failures]
  Q1 --> DD[deduplicate]
  DD --> Q2[unique rules]
  Q2 --> G[thresholds]
  G --> A[audit columns]
  A --> W[write target<br/>+ quarantine]
```

Steps 1-7 run batch by batch (64 Ki rows); deduplication, unique rules, thresholds and
the write need the whole curated set. Nothing is written when the job fails.

## Quick start

```bash
cd processors/rust/silver
cargo build --release                      # target/release/rust-silver
./target/release/rust-silver --job examples/orders.yaml   # edit the /lake/ paths first
# or inline:
./target/release/rust-silver --job-json '{"version": 1,
  "source": {"path": "/lake/bronze/crm/customers"},
  "transform": {"snake_case": true, "trim": true, "cast": {"customer_id": "bigint"}},
  "target": {"path": "/lake/silver/crm/customers"}}'
```

The last stdout line is the result:

```json
{"status":"ok","engine":"rust","layer":"silver","mode":"overwrite","rows_in":4,"rows_filtered":0,
 "rows_deduplicated":0,"rows_rejected":0,"rows_quarantined":0,"rows_out":4,
 "quality":[{"rule":"cast_failed:customer_id","action":"fail","violations":0}],
 "rows_total":4,"source":"/lake/bronze/crm/customers","target":"/lake/silver/crm/customers",
 "files":["part-00000-6c1d….parquet"],"quarantine":null,"run_id":"6c1d…",
 "columns":[{"name":"customer_id","type":"bigint","source":"customer_id"}, …],
 "processed_at":"2026-12-20T21:00:00.123456Z",
 "started_at":"2026-12-20T21:00:00Z","finished_at":"2026-12-20T21:00:00Z"}
```

Examples: [`examples/orders.yaml`](examples/orders.yaml) (every curation step, merge,
quarantine, record hash; run by `tests/cli.rs`) and
[`examples/s3_minio.yaml`](examples/s3_minio.yaml) (daily partition slice on MinIO,
`overwrite_partitions`).

## CLI

```
rust-silver --job /path/to/job.yaml      # YAML (or JSON) file
rust-silver --job-json '{"version": 1, ...}'
rust-silver --version | --help
```

| exit | status | meaning |
|------|--------|---------|
| 0 | `ok` | success |
| 1 | `error` | runtime failure: I/O, missing column, unsupported cast, SQL error |
| 1 | `failed` | a quality gate (`action: fail` rule or a threshold); the line has the counts and `quality` |
| 2 | `invalid` | invalid job or command line, detected before any I/O |

Logs go to stderr: `RUST_LOG=debug` for more, `LOG_FORMAT=json` for JSON lines.

## engine_options.rust

Validated strictly (unknown key = exit 2); the `duckdb`/`spark` entries are ignored.

| key | type | default | meaning |
|-----|------|---------|---------|
| `target_partitions` | int ≥ 1 | CPU count | worker threads of the async runtime (S3 I/O) |
| `batch_size` | int ≥ 1 | 65536 | rows per Arrow batch when reading |
| `max_rows_per_file` | int ≥ 1 | unlimited | split output files (per partition directory) |
| `row_group_size` | int ≥ 1 | 1048576 (parquet-rs) | rows per Parquet row group |

## Types, rules and modes

Everything is in the [spec](../../SILVER_JOB_SPEC.md): types and cast grammars, quality
rules and actions, thresholds, quarantine, stored results, audit columns and `_record_hash`, the five
write modes, file names, the result line. Highlights:

- Types: `string` utf8, `int` int32, `bigint` int64, `double` float64,
  `decimal(p,s)` decimal128, `boolean`, `date` date32, `timestamp` timestamp(µs, UTC).
  Uncast columns keep their bronze type (timestamps become µs UTC, strings plain utf8);
  an uncast integer/float column with a `default` widens to bigint/double, as SQL
  `coalesce(col, <literal>)` does on the other engines.
- Casts from strings use the spec's regex grammars (`regex` crate), never Arrow's
  own string parsing; double → decimal is `x * 10^s` in double arithmetic, then rounded
  half away from zero (as DuckDB; see the spec's "Engine differences").
- `_record_hash`: canonical texts (spec table) joined by U+001F, NULL = U+001E, SHA-256
  hex. Doubles use the first of 15, 16 or 17 significant digits that reads back as the
  same double, exactly like the DuckDB and Spark engines. That equals the shortest
  representation for every normal double; for **subnormal** doubles (|x| < 2.2e-308)
  it is longer than Ryu's shortest (`5e-324` hashes as `4.94065645841247e-324`), on
  purpose, so that the three engines agree.
- `_silver_processed_at` is the run's start time, the same for every row.

## How it works

| module | role |
|--------|------|
| `job.rs` | strict parsing of the job (YAML/JSON) into structs; every exit-2 check |
| `types.rs` | silver types, cast grammars, strftime → regex, literals, decimal and double text |
| `naming.rs` | snake_case, hive partition escaping |
| `plan.rs` | job + bronze schema → columns, names, types; every schema check (exit 1) before any data is processed |
| `reader.rs` | list `*.parquet` (skip `_`/`.`), hive partitions as strings, union schema, normalised types |
| `cast.rs` | cleaning, casts, defaults, canonical text, typed values for rules |
| `sql.rs` | `source.where`, `transform.filters`, `expression` rules: DataFusion parser + type coercion + physical expressions on Arrow batches |
| `pipeline.rs` | the step order; dedup/merge/unique with `arrow-row` (byte-comparable rows) |
| `writer.rs` | `part-<5 digits>-<run uuid>.parquet`, `col=value/` dirs, safe commit per mode |
| `storage.rs` | local disk (`std::fs`) and S3 (`object_store`, rustls, AWS default credentials) |

**Deduplication and merge** use Arrow's row format: the key columns are encoded into
byte strings (NULLs equal, `-0.0` = `0.0`), the ordering columns with the sort options of
the spec (`latest` = `DESC NULLS LAST`, `earliest` = `ASC NULLS FIRST`, ties broken by the
remaining output columns in output order; for merge the incoming row wins a tie), and the
smallest ordering row per key is kept.

**Writes** follow the spec's safe overwrite: every new file is written first (local:
hidden temporary name, then rename; S3: one PUT or a multipart upload, both atomic per
object), then the files the mode replaces are deleted. A failed run deletes the files it
already wrote and leaves the previous dataset untouched. Readers listing the directory
during the short swap may see both generations (as on the other engines).

## Why DataFusion for SQL only

The spec has three SQL texts (`source.where`, `filters`, `expression` rules) in a
"portable subset" that DuckDB, Spark SQL and DataFusion parse the same way, so the Rust
engine needs a real SQL parser with SQL type coercion and three-valued logic. DataFusion
provides exactly that as a library (`parse_sql_expr` + `create_physical_expr`, evaluated
directly on Arrow record batches), on the same arrow-rs 60 release train as
`processors/rust/bronze`. Identifier normalisation is turned off so names match exactly.

Everything else is plain Rust over Arrow arrays, not DataFusion plans, because the spec
fixes semantics that SQL engines differ on and that are easier to get exact by hand:
strict cast grammars (DataFusion's casts accept `1e3` as an int, `nan`, `24:00`...),
half-away-from-zero decimal rounding, the canonical text of every type, cast-failure
flags that bypass filters, per-row rejection reasons, and the deterministic tie-breaking
of deduplicate/merge. The cost is that the rows are in memory (DataFusion plans could
spill; see [Differences and limits](#differences-and-limits)). Only DataFusion's `sql`,
`string_expressions` and `unicode_expressions` features are compiled in (no Parquet
datasource, no object store integration).

## S3 and MinIO

```yaml
source:
  path: s3://lake/bronze/erp/orders
  s3: {endpoint_url: "http://minio:9000", allow_http: true, region: us-east-1}
target:
  path: s3://lake/silver/erp/orders
  s3: {endpoint_url: "http://minio:9000", allow_http: true}   # also used for the quarantine
```

Credentials come from the AWS default chain of `object_store`: `AWS_ACCESS_KEY_ID` /
`AWS_SECRET_ACCESS_KEY` (+ `AWS_SESSION_TOKEN`), web identity (`AWS_ROLE_ARN` +
`AWS_WEB_IDENTITY_TOKEN_FILE`, i.e. IRSA on EKS), ECS/EKS container credentials or the
instance profile. The region is `s3.region`, else `AWS_REGION` / `AWS_DEFAULT_REGION`,
else `us-east-1`. With `endpoint_url` the client uses path-style requests. TLS is rustls
with the Mozilla roots compiled in (`webpki-roots` via object_store); a private CA for
MinIO over https is not supported yet (use `allow_http` inside the cluster).

## Airflow

```yaml
tasks:
  - task_id: silver_orders
    operator: kubernetes_pod
    upstream: bronze_orders
    image: rust-silver:1.0.0             # the registry is prepended by the DAG factory
    service_account_name: silver-runner  # IRSA role: read bronze, write silver + quarantine
    arguments: ["--job", "/jobs/orders.yaml"]
    volumes:
      - {name: jobs, mount_path: /jobs, config_map: silver-jobs-erp}
    resources:
      requests: {cpu: "1", memory: 2Gi}
      limits: {cpu: "2", memory: 2Gi}
    execution_timeout: 1h
```

A quality gate failure exits 1, so the task fails; set `retries: 0` on silver tasks whose
failures are data problems.

## Deployment requirements

| Item | Value |
|------|-------|
| Image | `<registry>/rust-silver:<tag>` (~180 MB: `gcr.io/distroless/cc-debian12:nonroot` + one binary); nothing is downloaded at run time |
| Runs as | a one-off Kubernetes pod per job (started by Airflow); exits when done |
| User | non-root, uid/gid 65532 (distroless `nonroot`), workdir `/home/nonroot`; no shell in the image |
| Ports | none exposed; outbound HTTPS (or HTTP with `allow_http`) to S3/MinIO only |
| Entrypoint | `/usr/local/bin/rust-silver`; arguments `--job <file>` or `--job-json <json>` |
| Env (optional) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` (MinIO / CI only), `AWS_REGION` / `AWS_DEFAULT_REGION`, `AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE` (injected by IRSA), `AWS_EC2_METADATA_DISABLED=true` off-cloud, `RUST_LOG`, `LOG_FORMAT=json` |
| Secrets | none in the cloud (IRSA); S3 keys as env vars only for local MinIO |
| Volumes | none required; optional ConfigMap for job files. Local-disk lakes need the lake mounted |
| Filesystem | writes only to the target, quarantine, results and run log locations; `readOnlyRootFilesystem: true` works (no temp files outside the lake) |
| S3 settings from env | job `s3` keys win; unset endpoint/region come from `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`. `allow_http` falls back to `AWS_ALLOW_HTTP` (true/false, empty = false; anything else is an invalid job) |

Sizing. Memory is roughly: the compressed bronze files of the run (held while reading)
+ 2-3× the decoded Arrow size of the curated rows (stage, deduplicated copy, output and
the Parquet buffer of the file being written). For `merge`, add the whole existing silver
table (it is read and rewritten). CPU: the work is mostly single-threaded per step; more
than 2 cores helps only S3 I/O.

| Job | Bronze rows per run (≈100 B/row) | CPU request / limit | Memory request / limit |
|-----|----------------------------------|---------------------|------------------------|
| small | < 1 M | 0.5 / 1 | 512Mi / 1Gi |
| medium | 1-10 M | 1 / 2 | 2Gi / 4Gi |
| large | 10-50 M | 2 / 2 | 8Gi / 12Gi (use `max_rows_per_file`); beyond that, use the DuckDB or Spark engine |

S3 permissions (IAM policy of the pod's role):

| Prefix | Actions | Why |
|--------|---------|-----|
| bucket of each prefix | `s3:ListBucket` (condition `s3:prefix` = the prefixes below) | list bronze files, existing silver/quarantine files |
| bronze `<bucket>/<bronze prefix>/*` | `s3:GetObject` | read bronze (read-only) |
| silver `<bucket>/<silver prefix>/*` | `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:AbortMultipartUpload` | read existing rows (merge), write new files (multipart above 16 MiB), delete replaced files |
| quarantine `<bucket>/<quarantine prefix>/*` | `s3:PutObject`, `s3:DeleteObject`, `s3:AbortMultipartUpload` (+ `s3:GetObject` not needed) | write rejected rows; `mode: overwrite` deletes the previous ones |
| results `<bucket>/<results prefix>/*` | `s3:PutObject` | one file per run; without the permission the job fails |
| run log `<bucket>/<run_log prefix>/*` | `s3:PutObject` | one file per run; without the permission the job warns and succeeds |

Kubernetes notes: a service account annotated for IRSA (`eks.amazonaws.com/role-arn`),
no static keys; requests = limits for memory; `activeDeadlineSeconds` /
`execution_timeout`. The process is stateless, so a retry simply re-runs the job
(overwrite and merge are idempotent; append is not).

## Development

```bash
export CARGO_TARGET_DIR=/somewhere/outside/the/repo   # optional
make lint               # cargo fmt --check + clippy --all-targets -D warnings, pedantic via Cargo.toml (docs/code-style.md)
make test-unit          # cargo test: no S3, no Docker, no network (unit + pipeline + CLI tests)
make test-integration   # S3: TEST_S3_ENDPOINT, else moto on a free port (venv under $CARGO_TARGET_DIR/test-venv)
make image              # docker build; behind a TLS proxy:
make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/path/ca.crt"
make test-image         # smoke, then tests/e2e_docker.sh: real jobs on local and S3 bronze files; fails without the image
make clean
```

Tests: `src/*` unit tests (grammars, snake_case, literals, casts, SQL subset, job
validation), `tests/pipeline.rs` (every step and mode end to end on temp dirs; the same
expectations as the DuckDB/Spark `test_pipeline.py`), `tests/cli.rs` (the binary with
`examples/orders.yaml`, exit codes), `tests/integration.rs` (S3: merge, quarantine,
partition escaping round-trip, missing bucket).

## Differences and limits

Checked row for row against the DuckDB engine (same jobs, compared result lines, Parquet
schemas and every row including `_record_hash`) on: the orders merge example (two runs),
every passthrough type with partitions (int8/uint32, float32/64 incl. NaN, ±0, ∞ and
subnormals, decimal, date, ns/ms timestamps with and without zone, binary, large strings),
numeric/date casts with quarantine, `on_cast_error: null`, rules/filters/where/dedup, and
snake_case + cleaning. Known differences:

| area | behaviour here | other engines |
|------|----------------|---------------|
| memory | all curated rows in memory, no spill | DuckDB spills to `temp_directory`; Spark to `/tmp` |
| YAML | YAML 1.2 (`serde_yaml_ng`): unquoted `yes`/`no`/`on`/`off` are strings | PyYAML (1.1) reads them as booleans; quote them as the spec says and both agree |
| union schema | files whose types differ only in physical form (e.g. timestamp ms vs µs, string vs large_string) are accepted | DuckDB accepts only string variants |
| nanosecond timestamps | rounded half away from zero to µs (as DuckDB) | Spark: not checked |
| dedup tie-break on doubles | `-0.0` sorts below `0.0` when *ordering* (keys treat them as equal) | DuckDB treats them as equal |
| `decimal256`, lists, structs, maps, intervals | passed through unchanged; cannot be cast or hashed (exit 1 when asked) | same rule |
| SQL errors | message `SQL error: ...` from DataFusion | engine-specific messages |

## Troubleshooting

| symptom | cause / fix |
|---------|-------------|
| exit 2 `unknown key(s) ...` | typo in the job; the message has the key path |
| exit 1 `column(s) X not found` | `select`/`rename` use **bronze** names, everything else **silver** names |
| exit 1 `cast_failed:<col> (action fail)` | bad values and the default `on_cast_error: fail`; use `quarantine` to inspect them |
| exit 1 `SQL error: Schema error: No field named ...` | a filter uses a bronze name, a quoted identifier or non-portable SQL |
| exit 1 `column '_silver_processed_at' becomes the reserved name` | the source is a silver table: `select` the business columns |
| exit 1 `merge: existing silver columns ... differ` | the job's output changed; run once with `mode: overwrite` |
| OOMKilled | raise the memory limit (see sizing), add `source.where` to read one slice, or use the DuckDB engine |
| S3 `AccessDenied` / `403` | the role lacks one of the actions above; `ListBucket` needs the bucket ARN |
| S3 errors with MinIO | set `endpoint_url` and `allow_http: true` for `http://`; the bucket must exist |
