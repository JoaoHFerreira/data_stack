# AGENTS.md: processors/duckdb/silver

Instructions for AI coding agents. Human docs: [README.md](README.md). Contract:
[processors/SILVER_JOB_SPEC.md](../../SILVER_JOB_SPEC.md). Repo conventions:
[docs/component-contract.md](../../../docs/component-contract.md).

## Purpose

A CLI image that curates one bronze Parquet dataset into silver (rename, clean, cast,
filter, deduplicate, validate, audit, write with overwrite/append/merge) following the
shared silver job spec. DuckDB is the compute engine; pyarrow does every byte of I/O
(local and S3). Airflow starts it as a pod; it never runs inside Airflow.

## Layout

```
processors/duckdb/silver/
├── AGENTS.md / README.md
├── Dockerfile                 # multi-stage; uv from PyPI; proxy CA as BuildKit secret; non-root uid 10001
├── Makefile                   # lint, test-unit, test-integration, test-docker, image, smoke, clean
├── pyproject.toml / uv.lock   # duckdb==2.0.1, pyarrow==26.0.1, pyyaml; dev: pytest ruff mypy moto boto3
├── examples/orders.yaml       # full job, also used by tests/integration/test_cli.py
├── src/silver_duckdb/
│   ├── cli.py                 # argparse (errors -> exit 2), logging to stderr, JSON result line, exit codes
│   ├── errors.py              # InvalidJob(2) / JobRuntimeError(1) / QualityGateFailed(1, status "failed")
│   ├── spec.py                # ENGINE-NEUTRAL: strict job parsing -> frozen dataclasses, options_validator
│   ├── silver_types.py        # ENGINE-NEUTRAL: types, regex grammars, strftime->regex, literal conversion
│   ├── naming.py              # ENGINE-NEUTRAL: snake_case, partition value escaping/parsing
│   ├── plan.py                # ENGINE-NEUTRAL: resolve job vs bronze schema; all schema checks (exit 1)
│   ├── sqlgen.py              # DuckDB SQL per step: clean, casts, canonical text/hash, rule predicates
│   ├── pipeline.py            # DuckDB orchestration: stage -> eval -> dedup -> unique -> gates -> write/merge
│   ├── storage.py             # pyarrow.fs: list (skip _/.), union schema, dataset, writers, delete
│   └── writer.py              # file naming, partition dirs (sorted stream), commit (safe overwrite)
└── tests/
    ├── helpers.py             # bronze() writer, run() in-process CLI, read()/rows()
    ├── unit/                  # no S3, no Docker, no network (108 tests)
    │   ├── test_naming.py test_types.py test_spec.py   # pure functions and validation
    │   ├── test_casts.py      # every cast rule on in-memory DuckDB
    │   └── test_pipeline.py   # every step/mode on tmp dirs
    └── integration/           # 6 tests
        ├── conftest.py        # S3 from TEST_S3_ENDPOINT else moto_server on 9104 (stopped after)
        ├── test_s3.py         # CLI subprocess on S3: merge, quarantine, partitions, errors
        ├── test_cli.py        # console script + examples/orders.yaml; exit 2 cases
        └── test_docker.py     # image end-to-end (skipped unless SILVER_IMAGE exists)
```

`spec.py`, `silver_types.py`, `naming.py` and `plan.py` are written to be engine-neutral:
the Spark silver engine (Python) will copy them unchanged (they are not shared as a
package so each image builds from its own folder). Keep them free of DuckDB imports.

## Commands

```bash
export UV_PROJECT_ENVIRONMENT=/tmp/<scratch>/venv   # optional: keep the venv out of the repo
make lint               # ruff check + ruff format --check + mypy
make test-unit          # fast, no services
make test-integration   # unset TEST_S3_ENDPOINT -> starts moto on 9104; CI sets it + AWS_* keys
make image              # sandbox: DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/root/.ccr/ca-bundle.crt"
make test-docker        # image + end-to-end test
make smoke
```

In this sandbox the shell has `AWS_ACCESS_KEY_ID=proxy-injected`; the S3 tests set their
own `test` keys, so run them as is (or `env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY`).

## Invariants: do not break

1. The spec is the contract (keys, defaults, step order, cast grammars, rule semantics,
   result line, file names, modes). Change `SILVER_JOB_SPEC.md` first, then every engine.
2. Validation (`spec.py`) is strict and I/O-free: unknown key → exit 2. Schema-dependent
   checks live in `plan.py` and are exit 1, raised before any data is processed.
3. Casts: value or NULL; a failure is "input NOT NULL and output NULL". String inputs go
   through the regex grammar of `silver_types.py` first; never rely on DuckDB's cast
   leniency. A cast failure is never dropped silently (filters cannot remove it).
4. `rows_in = rows_filtered + rows_deduplicated + rows_rejected + rows_out`, always.
5. Nothing is written when the job fails; overwrite deletes old files only after all new
   files (target and quarantine) are written; append never deletes.
6. No downloads at run time: no DuckDB extension is used; all I/O is pyarrow.
7. Hidden working columns start with `__s_`; bronze columns with that prefix are refused.
8. Unit tests never touch a network service. Anything that does goes in `tests/integration`.
9. S3 endpoint/region/plain-http: job `s3` keys win, unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (S3 paths only, resolved at parse time; spec "S3 settings from the environment"). `tests/unit/test_s3_env.py` covers the precedence.

## How to

- **Add a curation step**: key + validation in `spec.py` (`_TRANSFORM_KEYS`, dataclass),
  schema checks in `plan.py`, SQL in `sqlgen.py`, wire it at the right level in
  `Pipeline._stage` (step order of the spec), a test in `test_pipeline.py`, a row in the
  spec and README. Then the same in the Spark/Rust engines and a conformance case once
  those exist.
- **Add a quality rule type**: `RULE_TYPES`/`_RULE_KEYS` + `_parse_rule` (default name),
  literal checks in `plan._check_rule`, predicate in `sqlgen.violation` (must be TRUE/FALSE,
  never NULL; NULL input passes except for `not_null`), unit tests, spec table.
- **Add a target type**: `silver_types.KINDS` + `parse_type`, `plan.SUPPORTED_CASTS` and
  `output_kind`, `sqlgen.sql_type` / `cast` / `canonical`, `writer.normalise_schema` if the
  Arrow type needs normalising, tests in `test_casts.py`.
- **Add an engine option**: `pipeline.OPTIONS`, use it in `Pipeline._connect` or the
  writer, a test, the README table.
- **Bump DuckDB/pyarrow**: change the pins, `uv lock`, `make lint test-unit test-integration test-docker`.

## Gotchas

- DuckDB 2.0 API: relations have no `fetchone()`; use `con.execute(...).fetchall()` for
  small results and `con.sql(...).to_arrow_reader(n)` to stream (an unconsumed `execute`
  result blocks the connection).
- DuckDB struct field names are case-insensitive: `regexp_extract(..., [names])` uses
  `year/month/.../minute`, not `%m`/`%M` letters.
- DuckDB `TRY_CAST` accepts `nan`, `inf`, `24:00:00` and rounds `42.7` to an int, which
  is why the grammars run first. `trim()` only removes spaces; use `sqlgen.trim_ws`.
- Write regexes with `[0-9]`, never `\d` (Unicode in Rust's regex, ASCII elsewhere).
- Hive partition values are read as strings (no type inference); `__HIVE_DEFAULT_PARTITION__`
  is NULL. Reading a silver table back with plain `pyarrow.dataset(partitioning="hive")`
  infers ints, which tests account for.
- GHCR and deb.debian.org are blocked in the sandbox: the Dockerfile installs uv with pip
  and needs no apt package.
