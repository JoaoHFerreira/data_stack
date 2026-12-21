# AGENTS.md: processors/silver_conformance

Instructions for AI coding agents. Human docs: [README.md](README.md). Contract:
[processors/SILVER_JOB_SPEC.md](../SILVER_JOB_SPEC.md). Repo conventions:
[docs/component-contract.md](../../docs/component-contract.md).

## Purpose

Cross-engine conformance suite: the same jobs on `processors/{duckdb,spark,rust}/silver`,
each engine compared with reviewed golden files (result lines, Parquet schemas, silver and
quarantine rows, `_record_hash`). It never changes an engine: a divergence becomes an
`xfail(strict=True)` with a reason, and is reported to the engine's owner.

## Layout

```
processors/silver_conformance/
├── Makefile                     # lint, test-unit, test-integration (ENGINES=), report, golden, image (no-op), clean
├── pyproject.toml / uv.lock     # pyarrow==26.0.1 (same pin as the engines); dev: pytest ruff mypy
├── golden/<case>.json           # expected normalised document per case (+ <case>.<engine>.json variants)
├── src/silver_conformance/
│   ├── canon.py                 # canonical text (spec _record_hash table), record_hash, read_dataset, normalise_result
│   ├── engines.py               # how to start each engine: local CLI or docker image; ENGINES selection; skip reasons
│   ├── cases.py                 # fixtures (pyarrow), jobs (@B/@S/@Q placeholders), allowances, xfails
│   ├── runner.py                # run_case -> document; hash self-check; allowances; diff; golden I/O
│   └── cli.py                   # silver-conformance list | run | golden
└── tests/
    ├── unit/                    # the comparator itself + catalogue/golden consistency (no engine)
    └── integration/test_conformance.py   # parametrised engine x case, marker `integration`
```

## Commands

```bash
export UV_PROJECT_ENVIRONMENT=/tmp/<scratch>/conf-venv   # optional
make lint
make test-unit                      # < 1 s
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
6. `make test-unit` needs no engine; `make test-integration` skips (never fails) a missing
   engine, with the reason.

## How to extend

- **New case**: fixture function + job in `cases.py`, add a `Case(...)` to `CASES`, run
  `make golden CASES=<name>`, review the JSON against the spec line by line, then
  `make report CASES=<name>` on every engine.
- **New spec feature**: add a case per behaviour (and failure path) once the engines
  implement it; until an engine does, xfail it there with the reason.
- **New engine**: add it to `engines.ENGINES` and `_local`/`_docker` discovery.
- When a divergence is fixed in an engine, the strict xfail turns into a failure (XPASS):
  delete the entry from `Case.xfail`.

## Divergences

Found by this suite (2026-12-21, engines at the current tree), marked xfail:

| case | engine | divergence | minimal reproduction |
|------|--------|------------|----------------------|
| `types_timestamp_nanos` | spark | Parquet `INT64 TIMESTAMP(NANOS)` (pyarrow/pandas default) fails: `[PARQUET_TYPE_ILLEGAL] Illegal Parquet type: INT64 (TIMESTAMP(NANOS,true))`, exit 1; spec Source says any unit is read as `timestamp(us, UTC)` (DuckDB/Rust do) | `pq.write_table(pa.table({"t": pa.array([0], pa.timestamp("ns"))}), "b/x.parquet")`, then `spark-silver --job-json '{"version":1,"source":{"path":"b"},"target":{"path":"s"}}'` |
| `types_unsigned` | spark | uint8/16/32/64 come out as int16/int32/int64/decimal(20,0) (spec: not-cast columns keep their bronze type; DuckDB/Rust keep uint*). Values and hashes are equal | the same with `pa.array([255], pa.uint8())`: Spark writes `int16` |
| `hash_subnormal_double` | duckdb, rust | subnormal doubles hashed with the first of 15/16/17 significant digits that round-trips (`5e-324` → `4.94065645841247e-324`, `1e-310` → `9.99999999999997e-311`), not the shortest round-trip text of the spec (`5e-324`) | `pa.table({"f": [5e-324]})` with `audit: {record_hash: true, processed_at: false, keep_lineage: false}`: DuckDB `9f3237…9464`, spec `sha256("5e-324")` = `c46e7c…a42a` |
| `hash_subnormal_double` | spark | `5e-324` hashed as `4.9e-324` (Java `Double.toString`), other subnormals correct, so Spark also differs from DuckDB/Rust (`fda641…f94f`) | same job |

Either the spec adopts the 15/16/17 rule for subnormals (and Spark follows), or the
engines switch to a real shortest round-trip (Ryu / `repr`); the suite follows the spec.

## Gotchas

- Spark: ~10 s per job (one JVM each); the full suite takes ~6-8 min for Spark alone.
- Golden `quarantine.path` is `@quarantine` (placeholder for the temp path).
- Partitioned outputs: partition columns are not in the files, so the hash self-check needs
  the hashed column order: `audit.record_hash_columns`, or `Case.hash_columns`.
- `pyarrow` decimal(38, s) needs a high-precision `decimal.Context` (see `canon._DEC_CTX`).
- The rust binary in a debug build is fine (each job is tiny).
