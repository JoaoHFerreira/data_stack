# AGENTS.md: processors/rust/bronze

Instructions for AI coding agents. Human docs: [README.md](README.md). Contract:
[processors/BRONZE_JOB_SPEC.md](../../BRONZE_JOB_SPEC.md). Build/test/ship rules:
[docs/component-contract.md](../../../docs/component-contract.md).

## Purpose

`rust-bronze` is a CLI image that copies one PostgreSQL/MySQL table or query to Parquet
(local directory or S3) with bounded memory, following the shared bronze job spec. Airflow
starts it as a `kubernetes_pod`; it never runs inside Airflow.

## Layout

```
processors/rust/bronze/
├── AGENTS.md / README.md
├── clippy.toml                 # too-many-lines-threshold = 60
├── Cargo.toml / Cargo.lock     # [lints.clippy] allows with reasons; arrow-* 60, parquet 60, object_store 0.14 move together; lock is committed
├── Dockerfile                  # rust:1.97-slim build (deps layer cached) -> distroless/cc nonroot
├── Makefile                    # lint, test-unit, test-integration, image, test-image, smoke, clean
├── .gitignore / .dockerignore  # target/ never in the repo or the build context
├── examples/                   # job files: postgres->S3, mysql query->local, local MinIO
├── src/
│   ├── main.rs                 # calls cli::main
│   ├── lib.rs                  # module map
│   ├── cli.rs                  # clap (--job / --job-json), logging to stderr, exit codes, result line
│   ├── error.rs                # Error::InvalidJob (exit 2) / Error::Runtime (exit 1)
│   ├── job.rs                  # serde model of the job, deny_unknown_fields everywhere but engine_options
│   ├── plan.rs                 # validation + defaults -> Plan; target path parsing; password from env
│   ├── decimal.rs              # decimal text -> scaled i128/i256, precision checks
│   ├── metadata.rs             # _ingested_at / _source columns
│   ├── partition.rs            # hive partitioning: value rendering, escaping, batch splitting
│   ├── writer.rs               # AsyncArrowWriter files: rollover, LRU partition files, memory budget, empty file
│   ├── storage.rs              # object_store local/S3, list/delete, staging -> commit protocol
│   ├── columns.rs              # column names and types of the result line
│   ├── run_log.rs              # the record of a run (run_log.path)
│   ├── pipeline.rs             # one run: preflight, write phase (SIGTERM-aware), commit, Summary
│   └── sources/
│       ├── mod.rs              # SourceStream (task + bounded channel), schema, batching, quoting
│       ├── postgres.rs         # tokio-postgres: read-only txn, prepare, ::text wrapper, COPY binary / portal
│       ├── pg_types.rs         # PG type -> Arrow mapping and binary decoders (numeric, dates, uuid, inet, ...)
│       ├── mysql.rs            # mysql_async: session setup, read-only txn, binary protocol streaming
│       ├── mysql_types.rs      # MySQL column metadata -> Arrow mapping and value decoders
│       └── tls.rs              # rustls (aws-lc-rs) configs: disable / require / verify-full
└── tests/
    ├── cli.rs                  # no services: exit 2 cases, usage, exit 1 on unreachable DB (part of test-unit)
    ├── integration.rs          # #[ignore]: Postgres, MySQL, S3; all types, modes, partitions, empty, S3
    ├── common/mod.rs           # run the binary, read Parquet, TEST_* settings
    ├── verify_pyarrow.py       # independent check of the output with pyarrow
    ├── s3_bucket.py            # creates the test bucket (boto3)
    ├── run_integration.sh      # venv (pyarrow, moto, boto3), moto on :9103 if TEST_S3_ENDPOINT unset, cargo test --ignored
    └── e2e_docker.sh           # the image with --network host against the DBs, local + S3, pyarrow checks
```

## Commands

```bash
export CARGO_TARGET_DIR=/tmp/<scratch>/rust-bronze/target   # optional: keep builds out of the repo
make lint                     # cargo fmt --check + cargo clippy --all-targets --locked -D warnings (pedantic via Cargo.toml)
make test-unit                # cargo test --locked (nothing external)
make test-integration         # needs TEST_PG_* / TEST_MYSQL_* (defaults localhost, test/test); moto auto-started
make image                    # sandbox: DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/root/.ccr/ca-bundle.crt"
make test-image               # built image: smoke + tests/e2e_docker.sh (Docker + DBs, psql, mysql); CI's image job
make CARGO_JOBS=2 test-unit   # limit parallel rustc jobs on a shared machine
cargo test --test integration -- --ignored postgres_   # one group, TEST_S3_ENDPOINT must be set for S3 tests
```

## Code style

**Toolchain:** `rust-toolchain.toml` pins the same Rust version as `RUST_VERSION` in the Dockerfile;
change both together. Unpinned, a new clippy release adds pedantic lints and breaks CI on its own.

[docs/code-style.md](../../../docs/code-style.md), Rust line: `make lint` runs
`cargo clippy --all-targets --locked -- -D warnings`. `clippy.toml` sets
`too-many-lines-threshold = 60`. Crate-wide allows (`missing_errors_doc`,
`missing_panics_doc`, `must_use_candidate`, `cast_precision_loss`) are listed with their
reason in `Cargo.toml [lints.clippy]`, the only place that turns `pedantic` on. Never pass
`-W clippy::pedantic` on the command line: it overrides those exceptions. Any other exception is a local
`#[expect(..., reason = "...")]` (narrowing casts that the format bounds, `match_same_arms`
in `classify`). Narrowing casts use `try_from`; long functions are split into named steps
(`plan::build_source` -> `password_from_env`, `parse_relation`, `resolve_batch_size`, ...;
`pipeline::copy_batches` + `ProgressLog`; `postgres::begin_read_only`,
`classify_columns`, `prepare_with_text_casts`; per-type decoders in `pg_types` /
`mysql_types` such as `decode_date`, `decode_timestamp`, `decimal_value`, `append_text`).
Comments only for decisions, spec rules and workarounds.

## Invariants: do not break

1. The spec is the contract: `--job`/`--job-json`, exit codes 0/1/2, nothing but the
   result JSON on stdout (last line, exact keys `status, engine, layer, rows, target,
   files, started_at, finished_at, run_id, ingested_at, columns`), file names `part-NNNNN-<uuid>.parquet`, metadata
   columns, the three modes. Changes go into `BRONZE_JOB_SPEC.md` first, then into all
   three engines.
2. Every validation error is `Error::InvalidJob` and happens in `plan.rs` before any I/O.
   New job keys need `deny_unknown_fields` structs and an `Option<T>` (null = default).
3. Bounded memory: never collect a whole result. Sources stream into builders and send
   batches through the bounded channel; the writer holds at most one row group per open file.
4. Writes go to `_staging-<run>/` and only `Storage::commit` moves them; `overwrite`
   deletes old objects only after every new file is in place. Paths are built with
   `object_store::path::Path::parse` (never `Path::from`, which re-encodes `%`).
5. Bronze never writes to the source: both sources run inside `READ ONLY` transactions.
6. Passwords only from the env var named in the job; `Secret` hides them from `Debug`; never
   log connection strings with passwords.
7. Types: integers keep width/sign, decimals stay decimal, timestamptz/MySQL TIMESTAMP are
   `timestamp[us, UTC]`. Any mapping change must update the README tables and the tests.
8. `cargo test` must never need a service: integration tests are `#[ignore]`.
9. The run record holds no value of a row, because records are kept: no `files` (hive folders)
   and no record for a failed run (database errors quote rows). It is written last, and its failure
   is only a warning.
10. S3 settings: `AmazonS3Builder::from_env()` first, then the job's `target.s3` keys override (spec "S3 settings from the environment"); keep that order.

`pipeline::run_from` takes the source as a future, so the unit tests run a whole job from memory
(`SourceStream::in_memory`).

## How to extend

- **A new engine option**: add the field to `RustOptions` (job.rs), resolve and validate it
  in `plan.rs` (with a unit test), use it, document it in the README options table.
- **A new source database**: add a `SourceType` variant (job.rs, default port), a
  `sources/<db>.rs` with `run(plan, schema_tx, batch_tx)` like `postgres.rs`, a
  `<db>_types.rs` mapping module with unit tests, a branch in `sources::open`, quoting,
  integration tests creating `rust_bronze_*` databases, README type table.
- **A new Postgres type**: add a `PgKind`, its `data_type()`, a decoder in
  `PgColumn::append_inner` (binary wire format), a unit test with raw bytes. Without a
  decoder a type is cast to text automatically (`PgKind::CastText`).
- **A new storage backend**: object_store has GCS/Azure; add the scheme in
  `plan::parse_location`, a `Location` variant and a builder branch in `Storage::open`.

## Gotchas

- arrow-* / parquet / object_store versions must stay in one release train (parquet 60
  needs object_store 0.14); connectorx was rejected because it pins arrow 56 + datafusion.
- `AsyncArrowWriter` takes `object_store::buffered::BufWriter` directly
  (`ParquetObjectWriter` is deprecated).
- One rustls provider (aws-lc-rs) for everything; `tls::install_crypto_provider` runs at start.
- object_store S3 `rename` = CopyObject + Delete, limited to 5 GiB objects: hence the
  4 GiB `max_bytes_per_file` cap on S3.
- `AWS_ENDPOINT_URL_S3` overrides the endpoint in object_store; the job's
  `endpoint_url` sets both keys so the job wins.
- In this sandbox `AWS_ACCESS_KEY_ID=proxy-injected` is set globally; the test scripts
  export `test`/`test` for moto.
- PostgreSQL sends domains as their base type; enums and citext are decoded as text by
  `Kind`/name; typmod `-1` means unconstrained numeric (string by default).
- MySQL DECIMAL precision is derived from the column length (`p + (s>0) + !unsigned`).
- Docker builds behind the proxy: `--network host`, `HTTPS_PROXY` build arg and the CA as
  a BuildKit secret (`CARGO_HTTP_CAINFO`); ghcr.io blobs are blocked here, Docker Hub and
  gcr.io work.
- The shared test databases are used by other components: only create/drop `rust_bronze_*`.
