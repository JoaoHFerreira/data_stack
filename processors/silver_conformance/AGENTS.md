# AGENTS.md: processors/silver_conformance

Instructions for AI coding agents. Human docs: [README.md](README.md). Contract:
[processors/SILVER_JOB_SPEC.md](../SILVER_JOB_SPEC.md). Repo conventions:
[docs/component-contract.md](../../docs/component-contract.md).

## Purpose

Cross-engine conformance suite: the same jobs on `processors/{duckdb,spark,rust}/silver`,
each engine compared with reviewed golden files (result lines, Parquet schemas, silver and
quarantine rows, `_record_hash`). It never changes an engine: a divergence becomes an
`xfail(strict=True)` with a reason, and is reported to the engine's owner.

CI builds the three engines and runs every case on each of them; a change to a silver engine runs
this suite too (`depends_on` in [ci/components.toml](../../ci/components.toml)). After changing an
engine, run `make engines` and `make test-integration` with `ENGINES=<engine>`: without `ENGINES` a
missing engine is only skipped locally.

## Layout

```
processors/silver_conformance/
├── Makefile                     # lint, test-unit, test-integration (ENGINES=), engines, report, golden, image (no-op), clean
├── pyproject.toml / uv.lock     # pyarrow==26.0.1 (same pin as the engines); dev: pytest ruff mypy; ruff rules
├── .flake8                      # CCR001 / ECE001 limits (docs/code-style.md; flake8 pinned in the Makefile)
├── golden/<case>.json           # expected normalised document per case (+ <case>.<engine>.json variants)
├── src/silver_conformance/
│   ├── canon.py                 # canonical text (_CANONICAL_TEXT table), record_hash, DatasetReader/read_dataset, read_results, normalise_result
│   ├── identity.py              # run_id, processed_at, columns and the run record against the files of the run
│   ├── engines.py               # Engine (command, run), parse_result_line; local CLI or docker image; ENGINES; required()
│   ├── cases.py                 # ValueAllowance.matches/note; fixtures (pyarrow), jobs (@B/@S/@Q/@R/@L placeholders), allowances, xfails
│   ├── runner.py                # run_case -> document; hash self-check; allowances; diff; golden I/O
│   └── cli.py                   # silver-conformance list | run (ConformanceReport) | golden
└── tests/
    ├── unit/                    # the comparator itself + catalogue/golden consistency (no engine)
    └── integration/test_conformance.py   # parametrised engine x case, marker `integration`
```

## Commands

```bash
export UV_PROJECT_ENVIRONMENT=/tmp/<scratch>/conf-venv   # optional
make lint                           # ruff (docs/code-style.md rules) + flake8 CCR001/ECE001 + mypy
make test-unit                      # < 1 s
make engines                        # build the engines in their folders; ENGINES= for some
make test-integration               # ENGINES=duckdb,spark,rust (default all); CONFORMANCE_RUNNER=local|docker
make report ENGINES=rust CASES="casts_strings mode_merge"   # human-readable OK/FAIL/XFAIL + differences
make golden [CASES=...] [GOLDEN_ENGINE=duckdb]               # then review `git diff golden/`
```

Local engine commands (sandbox values in this repo's dev setup, adapt):

```bash
export DUCKDB_SILVER_CMD=<duckdb venv>/bin/duckdb-silver     # uv sync in processors/duckdb/silver
export SPARK_SILVER_CMD=<spark venv>/bin/spark-silver        # make venv in processors/spark/silver; JRE 17+
export RUST_SILVER_CMD=$CARGO_TARGET_DIR/debug/rust-silver   # cargo build in processors/rust/silver
```

`*_SILVER_CMD` may contain arguments (shell-split). Docker: `*_SILVER_IMAGE` or
`IMAGE_REGISTRY`/`IMAGE_TAG`.

## Invariants: do not break

1. **Golden files are the spec, not an engine.** They are generated from DuckDB but every
   value was reviewed against SILVER_JOB_SPEC.md; `_record_hash` in them is always
   recomputed by `canon.record_hash` (`runner.spec_hashes`). Never regenerate golden files
   to make a failing engine pass: find out which side is wrong first.
2. Allowances are only for differences that the spec's *Engine differences* section
   documents, and as narrow as possible: engine + table + column + golden value + allowed
   value + row selector (`ValueAllowance`). Wider documented differences (which rows a
   regex keeps) get an engine-specific golden file listed in `Case.engine_golden` with the
   reason; `test_engine_golden_differs_from_main` fails if the variant becomes redundant.
3. Undocumented differences are `Case.xfail[engine] = reason` (strict): never an allowance.
   Put the diverging input in its **own small case** so the rest of the coverage still
   runs on that engine.
4. Every case's bronze is built with pyarrow in `cases.py` (byte-identical input for all
   engines). Each run of a multi-run case gets a fresh bronze; target and quarantine stay.
5. Comparison is order-insensitive for rows and files, sensitive to everything else
   (column order, types, nullability, counts, rule order in `quality`).
6. `make test-unit` needs no engine. A missing engine **fails** `make test-integration` in CI and
   when `ENGINES` names it (`engines.required`); only an engine nobody asked for is skipped. The
   suite was once green in CI with every case skipped.
7. `make engines` builds exactly where `engines.py` looks: change both together.

## How to extend

- **New case**: fixture function + job in `cases.py`, add a `Case(...)` to `CASES`, run
  `make golden CASES=<name>`, review the JSON against the spec line by line, then
  `make report CASES=<name>` on every engine.
- **New spec feature**: add a case per behaviour (and failure path) once the engines
  implement it; until an engine does, xfail it there with the reason.
- **New engine**: add it to `engines.ENGINES`, `_local`/`_docker` discovery, `ALL_ENGINES` and an
  `engine-<name>` target in the Makefile, and `depends_on` in `ci/components.toml`.
- When a divergence is fixed in an engine, the strict xfail turns into a failure (XPASS):
  delete the entry from `Case.xfail`.

## Divergences

None open. Found by this suite on 2026-12-21 and resolved the same day:

| case | engine | divergence | resolution |
|------|--------|------------|------------|
| `types_timestamp_nanos` | spark | `INT64 TIMESTAMP(NANOS)` failed with `[PARQUET_TYPE_ILLEGAL]`, exit 1 | Spark silver reads NANOS columns with `spark.sql.legacy.parquet.nanosAsLong` and rounds to microseconds with integer arithmetic |
| `types_unsigned` | spark | uint8/16/32/64 written as int16/int32/int64/decimal(20,0) | Spark silver rewrites the staged files that carry uncast unsigned columns with pyarrow |
| `hash_subnormal_double` | duckdb, rust, spark | DuckDB/Rust hashed subnormals with the first of 15/16/17 digits that round-trips (`5e-324` → `4.94065645841247e-324`), the spec said shortest (`5e-324`), Spark printed `4.9e-324` | the spec adopted the 15/16/17 rule (`canon.double_text`, golden regenerated); Spark silver rounds the exact expansion of subnormals |

## Code style

[docs/code-style.md](../../docs/code-style.md), same lint setup as `processors/duckdb/silver`
(ruff section of `pyproject.toml`, `.flake8`, pinned flake8 plugins in the Makefile). Global
ignores, each with its reason in `pyproject.toml`: `TRY003` (the message is the diagnostic in the
report), `PLR2004` in tests only. Fix new findings by refactoring, not by adding ignores.

## Gotchas

- Spark: ~10 s per job (one JVM each); the full suite takes ~6-8 min for Spark alone.
- Golden `quarantine.path` is `@quarantine` (placeholder for the temp path).
- Partitioned outputs: partition columns are not in the files, so the hash self-check needs
  the hashed column order: `audit.record_hash_columns`, or `Case.hash_columns`.
- `pyarrow` decimal(38, s) needs a high-precision `decimal.Context` (see `canon._DEC_CTX`).
- The rust binary in a debug build is fine (each job is tiny). A release build in the same target
  folder wins over it, also when it is older.
- CI caches the Rust build (`rust_workspace` in `ci/components.toml`). The cache key is the job name
  and the lockfile, so this suite shares it with `rust-silver / test-integration`; both build the
  debug profile. With another profile here, give it its own key.
