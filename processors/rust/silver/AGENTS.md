# AGENTS.md: rust-silver

The Rust engine for [`processors/SILVER_JOB_SPEC.md`](../../SILVER_JOB_SPEC.md). Its output must match
`processors/duckdb/silver` and `processors/spark/silver` row for row, including Parquet types and
`_record_hash`. The spec is the source of truth. If you change behaviour here, change the spec and
all three engines together.

## Layout
- `src/job.rs`: strict job parsing (exit 2). `src/plan.rs`: schema checks (exit 1, before any data is read).
- `src/types.rs`, `src/cast.rs`: grammars, casts, canonical text. `src/sql.rs`: DataFusion expressions only.
- `src/reader.rs`, `src/writer.rs`, `src/storage.rs`: I/O for local disk and S3.
- `src/pipeline.rs`: step order, dedup/merge/unique, report. `src/cli.rs`: result line and exit codes.
- `tests/pipeline.rs` ports `test_pipeline.py`; the `src/cast.rs` tests port `test_casts.py`.
- `tests/integration.rs` (#[ignore]) is run by `tests/run_integration.sh` against moto.

## Commands
```bash
export CARGO_TARGET_DIR=/tmp/somewhere   # keep build output out of the repo
make lint test-unit
TEST_VENV=/path/venv make test-integration   # or TEST_S3_ENDPOINT=http://host:port
make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=<ca.crt>"
make smoke clean
```

## Invariants
- The keys of the result line come in DuckDB's order; the last stdout line is always JSON.
- Double canonical text tries 15, then 16, then 17 significant digits (`canonical_double`). This is NOT Ryu shortest: subnormal doubles differ.
- double to decimal is `round(x*10^s)` in f64, half away from zero. ns to µs timestamps are also rounded half away from zero.
- An uncast int/float column with a default widens to Int64/Float64.
- Cast failures bypass filters. Rejection reasons are joined in rule order.
- Ordering: latest = DESC NULLS LAST, earliest = ASC NULLS FIRST, ties broken by the remaining output columns; in merge the incoming row wins.
- Nothing is written when a gate fails. On error the run deletes the files it wrote.
- S3: `AmazonS3Builder::from_env()` then job values; region via `resolved_region`. Known gap vs the spec: `AWS_ALLOW_HTTP` is ignored because `allow_http` is a plain bool (default false) always passed to the builder.

## Extending
- A new job key: add it to `job.rs` (unknown keys must stay errors), then update the spec and the other engines.
- A new cast: add it to `cast_supported` in `plan.rs` and a branch in `cast.rs`, and port the tests from the Python engines.
- Check every change against DuckDB: run the same job on both engines and compare the rows and hashes.

## Gotchas
- Do not use Arrow's string casts for silver casts; they accept inputs the spec rejects.
- `prep_null_mask_filter` panics on masks without nulls; use the manual mask in `reader.rs`/`sql.rs`.
- Do not name a Docker ARG `CARGO_BUILD_JOBS`: cargo reads it and rejects an empty value.
- YAML is 1.2, so quote yes/no.
