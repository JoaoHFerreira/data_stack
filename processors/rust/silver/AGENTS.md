# AGENTS.md: rust-silver

The Rust engine for [`processors/SILVER_JOB_SPEC.md`](../../SILVER_JOB_SPEC.md). Its output must match
`processors/duckdb/silver` and `processors/spark/silver` row for row, including Parquet types and
`_record_hash`. The spec is the source of truth. If you change behaviour here, change the spec and
all three engines together.

## Layout
- `src/job.rs`: strict job parsing (exit 2). `src/plan.rs`: schema checks (exit 1, before any data is read).
- `src/types.rs`, `src/cast.rs`: grammars, casts, canonical text. `src/sql.rs`: DataFusion expressions only.
- `src/reader.rs`, `src/writer.rs`, `src/storage.rs`: I/O for local disk and S3.
- `src/results.rs`: the file `quality.results` keeps of a run (name, schema, rows). `src/run_log.rs`: the
  file `run_log` keeps (job and result line). `src/columns.rs`: `columns` of the result line.
- `src/pipeline.rs`: step order, dedup/merge/unique, report. `src/cli.rs`: result line and exit codes.
- `src/naming.rs`: snake_case and partition values. `src/lib.rs` is the module map; `src/main.rs` only calls `cli`.
- `examples/`: job files. `tests/cli.rs` and the image test read `orders.yaml`.
- `tests/pipeline.rs` ports `test_pipeline.py`; the `src/cast.rs` tests port `test_casts.py`.
- `tests/integration.rs` (#[ignore]) is run by `tests/run_integration.sh` against moto.

## Commands
```bash
export CARGO_TARGET_DIR=/tmp/somewhere   # keep build output out of the repo
make lint test-unit                          # lint = fmt --check + clippy -D warnings (pedantic via Cargo.toml)
TEST_VENV=/path/venv make test-integration   # or TEST_S3_ENDPOINT=http://host:port
make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=<ca.crt>"
make test-image               # the built image on bronze files; fails without one; CI's image job, CD and releases
make CARGO_JOBS=2 test-unit   # fewer compilers at once on a shared machine
make clean
```

## Code style
**Toolchain:** `rust-toolchain.toml` pins the same Rust version as `RUST_VERSION` in the Dockerfile;
change both together. Unpinned, a new clippy release adds pedantic lints and breaks CI on its own.

[docs/code-style.md](../../../docs/code-style.md), Rust line: `make lint` runs
`cargo clippy --all-targets --locked -- -D warnings`; `clippy.toml` sets
`too-many-lines-threshold = 60`. Crate-wide allows (`missing_errors_doc`, `missing_panics_doc`,
`must_use_candidate`, `cast_precision_loss`) carry their reason in `Cargo.toml [lints.clippy]`
the only place that turns `pedantic` on. Never pass `-W clippy::pedantic` on the command line:
it overrides those exceptions.
Other exceptions are local `#[expect(..., reason = "...")]`. Structure after the cleanup:
- `plan.rs`: `BronzeColumns` (bronze lookup, select/exclude/rename), `silver_names`, `SilverNames`
  (silver lookup), `build_column` + `check_cast`, and `Plan::resolve_cleaning / resolve_defaults /
  resolve_hash_columns / check_target`. Check order (= which error is reported first) is unchanged.
- `job.rs`: one `parse_*` per job key (`parse_rename`, `parse_casts`, `parse_rules`,
  `column_rule_kind`, `resolve_merge_keys`, ...).
- `cast.rs`: `cast_column` dispatches to `cast_from_<category>`; string parsing in `parse_*_text`.
- `pipeline.rs`: `CompiledChecks` (all SQL/regex compiled up front), `RowVerdicts` (severity +
  reasons per row), `stage_column`, `write_output`, merge helpers (`check_same_columns`,
  `align_existing`, `check_same_types`, `union_incoming_first`, `merge_order`).
- `reader.rs`: `FileLayout` maps one file onto the union schema; `keep_true_rows` applies `WHERE`.

## The image test
`tests/e2e_docker.sh` (`make test-image`) runs the image: `examples/orders.yaml` on a mounted local lake, a partitioned
job from S3 to S3, and a job that its quality gate stops. `tests/e2e_data.py` writes the bronze files and checks rows,
types, `_record_hash` (computed from the spec's text, not copied from an output), quarantine reasons and result lines.
It needs Docker and `python3` with `venv`; S3 is `TEST_S3_ENDPOINT`, else a moto it starts (`TEST_MOTO_PORT`, 9105).
A change of `examples/orders.yaml` changes what this test expects.

## Build time
`[profile.release]` has `lto = false`; keep it unless the owner prefers a few percent of speed over build time.
With `lto = "thin"`, cargo only makes bitcode of the dependencies, and the code of all of them (DataFusion most) is made
in the last link of the binary. The dependency layer of the Dockerfile could not keep that work: every change of
`src/` paid it again. Without it, the last step only compiles this crate. The cost, measured when it changed with a
job that uses every step: 2 to 4 % more instructions (cachegrind), wall time within the noise of the machine, and a
binary that is not larger. To measure it again, build both with `CARGO_PROFILE_RELEASE_LTO` and compare them on one job.
When the build is slow again, look in the job log for which `cargo build` step takes the time, and whether the steps
above it say `CACHED`.

## Invariants
- The keys of the result line come in DuckDB's order; the last stdout line is always JSON.
- Double canonical text tries 15, then 16, then 17 significant digits (`canonical_double`). This is NOT Ryu shortest: subnormal doubles differ.
- double to decimal is `round(x*10^s)` in f64, half away from zero. ns to µs timestamps are also rounded half away from zero.
- An uncast int/float column with a default widens to Int64/Float64.
- Cast failures bypass filters. Rejection reasons are joined in rule order.
- Ordering: latest = DESC NULLS LAST, earliest = ASC NULLS FIRST, ties broken by the remaining output columns; in merge the incoming row wins.
- No data is written when a gate fails; only its results are stored. On error the run deletes the
  files it wrote and stores no results. Results are stored before the replaced files are deleted.
- S3: `AmazonS3Builder::from_env()` then job values; region via `resolved_region`. `allow_http` omitted in the job → `AWS_ALLOW_HTTP` (`env_allow_http` in job.rs), as the spec says.

## Extending
- A new job key: add it to `job.rs` (unknown keys must stay errors), then update the spec and the other engines.
- A new cast: add it to `cast_supported` in `plan.rs` and a branch in `cast.rs`, and port the tests from the Python engines.
- Check every change against DuckDB: run the same job on both engines and compare the rows and hashes.

## Gotchas
- Do not use Arrow's string casts for silver casts; they accept inputs the spec rejects.
- `prep_null_mask_filter` panics on masks without nulls; use the manual mask in `reader.rs`/`sql.rs`.
- Do not name a Docker ARG `CARGO_BUILD_JOBS`: cargo reads it and rejects an empty value.
- YAML is 1.2, so quote yes/no.
