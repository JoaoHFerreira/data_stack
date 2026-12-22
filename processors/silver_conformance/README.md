# Silver conformance suite

Runs the same silver jobs ([`SILVER_JOB_SPEC.md`](../SILVER_JOB_SPEC.md)) on the three silver
engines — [`duckdb/silver`](../duckdb/silver), [`spark/silver`](../spark/silver),
[`rust/silver`](../rust/silver) — and compares each engine with **golden files**:

- the result line of every run (exit code, status, every row count, `quality` entries,
  quarantine presence),
- the Parquet schema of the silver and quarantine datasets (column names, order, Arrow
  logical types, nullability) and the hive partition columns,
- every silver and quarantine row (canonical text of each value, `_rejection_reason` and
  `_record_hash` included; rows compared as a multiset, since row order and file split are
  not part of the contract),
- the stored results (`quality.results`) of the cases that keep them: every column and row,
  and the file name, which the suite computes itself,
- `_record_hash` against the spec directly: the suite recomputes the SHA-256 of each row's
  canonical values, independently of any engine.

It is a test suite, not a deployable component: there is no image of its own. It drives the
engines either through their local CLIs or through their images.

## Quick start

```bash
cd processors/silver_conformance
export UV_PROJECT_ENVIRONMENT=/tmp/conf-venv        # optional: venv outside the repo
make lint                                          # ruff + flake8 (docs/code-style.md) + mypy
make test-unit                                     # the comparator itself, no engine
make engines                                       # build the engines in their folders (or point at others, below)
make test-integration                              # every engine that is installed
make test-integration ENGINES=duckdb,rust          # these engines; a missing one fails
make report ENGINES=spark CASES="mode_merge orders_merge"   # plain OK/FAIL table with the differences
CONFORMANCE_RUNNER=docker make test-integration    # the images duckdb-silver:dev, spark-silver:dev, rust-silver:dev
```

A missing engine (no CLI, no image, no Docker daemon):

| Run | Result |
|-----|--------|
| local, `ENGINES` not set | its cases are **skipped** with the reason |
| `ENGINES` names it (or `silver-conformance run --engines`) | its cases **fail** |
| CI (the variable `CI` is set, as GitHub does) | its cases **fail**, for all engines when `ENGINES` is not set |

A green local run can therefore have skipped an engine: read the summary line.

With `CI` set, `make test-integration` runs `make engines` first. That builds what the table below
looks for: the virtual environments of DuckDB and Spark, and a debug build of Rust. `make engines`
does not replace a Rust release build that is already there, and the suite prefers that one: remove
it, or set `RUST_SILVER_CMD`, to test a new debug build.

### Where the engines come from

| runner | engine | command / image (first match wins) |
|--------|--------|------------------------------------|
| `local` (default) | duckdb | `$DUCKDB_SILVER_CMD`, `../duckdb/silver/.venv/bin/duckdb-silver`, `duckdb-silver` on PATH |
| | spark | `$SPARK_SILVER_CMD`, `../spark/silver/.venv/bin/spark-silver`, `spark-silver` on PATH (needs a JRE 17+; no jars for local disk) |
| | rust | `$RUST_SILVER_CMD`, `$CARGO_TARGET_DIR/{release,debug}/rust-silver`, `../rust/silver/target/{release,debug}/rust-silver`, `rust-silver` on PATH |
| `docker` | each | `$<ENGINE>_SILVER_IMAGE`, else `[$IMAGE_REGISTRY/]<engine>-silver:$IMAGE_TAG` (default tag `dev`); built with `make -C ../<engine>/silver image` |

With Docker the case's temporary lake is mounted at the same path inside the container and
the container runs as the calling user. Spark jobs get `engine_options.spark` = 2 cores, 1 GB
driver, 4 shuffle partitions (the other engines ignore that entry).

Duration on a laptop-class machine: DuckDB ~10 s, Rust ~10 s (debug build), Spark ~6 min
(one JVM per job, ~10 s each).

## Cases

`make report` / `silver-conformance list` prints them:

| area | cases |
|------|-------|
| passthrough types | `types_passthrough` (int8..64, float32/64 incl. NaN/±Inf/-0.0, decimal(10,2)/(38,8), date edges, ms/s timestamps with and without zone, bool, binary, large string, hive partitions in and out incl. `__HIVE_DEFAULT_PARTITION__` and `%2F`), `types_timestamp_nanos`, `types_unsigned`, `hash_subnormal_double` |
| casts | `casts_quarantine` (typed → decimal/int/double/timestamp/date, `on_cast_error: quarantine`), `casts_null` (`on_cast_error: null` + defaults), `casts_strings` (string → every type: grammars, separators, `format`, boolean lists), `double_to_decimal_half` |
| rules + filters | `rules_filters_dedup_earliest` (`source.where`, filters, defaults, every rule type and action, thresholds that pass, quarantine overwrite run twice), `regex_subset`, `regex_unicode_digit` |
| dedup | `dedup_latest` (NULL ordering, full ties), `dedup_latest_default_order`, earliest above |
| modes | `mode_overwrite`, `mode_overwrite_partitions`, `mode_append`, `mode_error_if_exists`, `mode_merge`, `mode_merge_partitioned`, `orders_merge` (the spec's full example), each run twice on the same lake; `empty_input`, `empty_input_partitioned` |
| naming / cleaning | `snake_case_cleaning` (snake_case + rename, every trim character, `null_values`, `empty_to_null` list, lower/upper) |
| stored results | `results_warn_and_rejected` (three jobs, one directory: a new run adds a result, a retry replaces its own), `results_gate_failed` (kept although no data is written), `results_nothing_to_keep` (no rules; status `error`), `results_not_writable` (the job fails and the lake stays as it was) |
| run and origin | `columns_and_their_origin` (`rename`, `snake_case`, `exclude`, a hive partition and the generated columns: name, type and bronze name of each), `run_log` (a good run, one stopped by a gate, one with an error: which leave a record), `run_log_not_writable` (a warning; the run is still `ok`) |
| failures | `gate_rule_fail`, `gate_cast_fail`, `gate_max_rejected_rows`, `gate_max_rejected_ratio` (exit 1, `failed`, nothing written), `error_invalid_job` (exit 2), `error_sql`, `error_missing_column` |

## What is normalised (not compared)

- `started_at`, `finished_at`, `engine`, `source`, `target`, `files`, `run_id`, `processed_at` of the result line; for
  `quarantine` only the path (as a placeholder) and whether files were written.
- Error messages: only the status; for `failed` the text before the first `:`
  (`quality gate failed`).
- `_silver_processed_at` values: replaced by `p0`, `p1`, ... (distinct run stamps in time
  order), so "existing rows keep their `_silver_processed_at`" in merge is still checked.
- In stored results: `started_at` (`p0`, `p1`, ...), `engine` (only checked to be the engine that ran),
  the lake's folder in `target`, a `run_id` the engine made up, and `error` as above.
- File names (except of stored results) and how rows are split into files; Parquet physical encodings.

What identifies the run is not in the golden files, but `identity.py` checks it against the lake of that
run, on each engine: `run_id` is the UUID of the file names, `processed_at` is a value of
`_silver_processed_at`, `columns` has the names and types of the files, and a run record holds the job
and the result line. A mismatch appears in the document as `wrong_identity` and fails the case.

## Known differences: allowances and expected failures

Differences that the spec documents ([Engine differences](../SILVER_JOB_SPEC.md#engine-differences))
get the narrowest allowance that expresses them; nothing else is tolerated.

| case | engine | allowance |
|------|--------|-----------|
| `double_to_decimal_half` | spark | value allowance: `f` may be `1.01` / `1.02` / `-1.01` where the golden has `1.00` / `1.01` / `-1.00`, only in rows `id` 1, 4, 5 (doubles just below a rounding half). The row's `_record_hash` must be the hash of Spark's own values |
| `casts_quarantine` | spark | the same for the quarantined row of `1.005` |
| `regex_unicode_digit` | rust | own golden file `golden/regex_unicode_digit.rust.json`: `\d` is Unicode-aware in Rust, so `AB-١٢` is kept (the pattern is outside the documented regex subset on purpose). The Java-regex side of the same difference is covered by Spark matching DuckDB on `regex_subset` and `regex_unicode_digit` |

Real divergences found by the suite are `xfail(strict=True)`: the test fails as soon as an
engine is fixed, so the marker is removed then. There are none open; see
[AGENTS.md](AGENTS.md#divergences) for the ones found and how they were resolved.

## Golden files

`golden/<case>.json` is the normalised document (runs, silver, quarantine) that every engine
must produce. They are generated from the reference engine (DuckDB) and **reviewed by hand
against the spec** (each grammar, rounding, mode and rule outcome); `_record_hash` values in
golden files are always the suite's own spec hash, never an engine's. Regenerate after a
deliberate spec change:

```bash
make golden                       # all cases from DuckDB (GOLDEN_ENGINE=duckdb)
make golden CASES=casts_strings   # one case
make golden GOLDEN_ENGINE=rust CASES=regex_unicode_digit   # an engine-specific variant
git diff golden/                  # review every changed value against the spec
```

## Deployment requirements

None: this folder is only run in development and CI. CI needs Python 3.12 + uv, a JDK 17+ and
Rust, and the package registries to build the engines. The cases themselves use no network, S3 or
database: each runs on a temporary local lake.
