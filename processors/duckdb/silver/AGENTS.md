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
├── .flake8                    # flake8 only for CCR001 (cognitive <= 12) and ECE001 (expression <= 7)
├── Makefile                   # lint, test-unit, test-integration, test-image, image, smoke, clean
├── pyproject.toml / uv.lock   # duckdb==2.0.1, pyarrow==26.0.1, pyyaml; dev: pytest ruff mypy moto boto3
├── examples/orders.yaml       # full job, also used by tests/integration/test_cli.py
├── src/silver_duckdb/
│   ├── cli.py                 # SilverCommand: argparse (errors -> exit 2), logging to stderr, JSON result line, exit codes
│   ├── errors.py              # InvalidJobError(2) / JobRuntimeError(1) / QualityGateError(1, status "failed")
│   ├── spec.py                # ENGINE-NEUTRAL: strict parsing -> frozen dataclasses; TransformParser,
│   │                          #   CastSpecParser, RuleParser, S3OptionsResolver, EngineOptionsValidator
│   ├── engine_options.py      # ENGINE, OPTIONS: what engine_options.duckdb takes; imports no DuckDB (make -C airflow check-pipelines)
│   ├── silver_types.py        # ENGINE-NEUTRAL: types, grammars, FormatCompiler (strftime->regex), LiteralConverter
│   ├── naming.py              # ENGINE-NEUTRAL: snake_case, partition value escaping/parsing
│   ├── plan.py                # ENGINE-NEUTRAL: PlanBuilder resolves job vs bronze schema; all schema checks (exit 1)
│   ├── sqlgen.py              # DuckDB SQL per step: clean, cast templates, DateTimeParseSql, canonical text, rules
│   ├── pipeline.py            # Pipeline: StageQuery -> eval -> dedup -> unique -> gates -> write/merge
│   ├── storage.py             # pyarrow.fs: list (skip _/.), union schema, dataset, writers, delete
│   ├── results.py             # ENGINE-NEUTRAL: the file quality.results keeps of a run (name, schema, rows)
│   ├── run_log.py             # ENGINE-NEUTRAL: the file run_log keeps of a run (job + result line)
│   └── writer.py              # DatasetWriter + FileOptions: file naming, partition dirs, commit (safe overwrite)
└── tests/
    ├── helpers.py             # bronze() writer, run() in-process CLI, read()/rows()
    ├── unit/                  # no S3, no Docker, no network
    │   ├── test_naming.py test_types.py test_spec.py   # pure functions and validation
    │   ├── test_casts.py      # every cast rule on in-memory DuckDB
    │   └── test_pipeline.py   # every step/mode on tmp dirs
    └── integration/
        ├── conftest.py        # S3 from TEST_S3_ENDPOINT else moto_server on 9104 (stopped after)
        ├── test_s3.py         # CLI subprocess on S3: merge, quarantine, partitions, errors
        ├── test_cli.py        # console script + examples/orders.yaml; exit 2 cases
        └── test_docker.py     # image end-to-end; without SILVER_IMAGE: skipped, but test-image fails
```

`spec.py`, `silver_types.py`, `naming.py`, `plan.py`, `results.py` and `run_log.py` are written to be engine-neutral:
the Spark silver engine (Python) copies them unchanged (they are not shared as a
package so each image builds from its own folder). Keep them free of DuckDB imports.

## Commands

```bash
export UV_PROJECT_ENVIRONMENT=/tmp/<scratch>/venv   # optional: keep the venv out of the repo
make lint               # ruff check + ruff format --check + mypy + flake8 (docs/code-style.md)
make test-unit          # fast, no services
make test-integration   # unset TEST_S3_ENDPOINT -> starts moto on 9104; CI sets it + AWS_* keys
make image              # sandbox: DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/root/.ccr/ca-bundle.crt"
SILVER_MOTO_PORT=9114 make test-integration   # another port for moto, when 9104 is taken
make test-image         # end-to-end test of the built image (CI's image job); fails without one
make smoke              # the image starts and answers
make test-unit PYTEST_ARGS="-q -k merge"   # other arguments for pytest
```

In this sandbox the shell has `AWS_ACCESS_KEY_ID=proxy-injected`; the S3 tests set their
own `test` keys, so run them as is (or `env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY`).

## Invariants: do not break

0. Code style is [docs/code-style.md](../../../docs/code-style.md), enforced by `make lint`
   (ruff rule set + mccabe 10 + PLR1702 3, flake8 CCR001 12 / ECE001 7, line length 110).
   Fix findings by refactoring; the only ignores are `TRY003` (messages are the result-line
   contract) and `PLR2004` in tests, each with its reason in `pyproject.toml`.

1. The spec is the contract (keys, defaults, step order, cast grammars, rule semantics,
   result line, file names, modes). Change `SILVER_JOB_SPEC.md` first, then every engine.
2. Validation (`spec.py`) is strict and I/O-free: unknown key → exit 2. Schema-dependent
   checks live in `plan.py` and are exit 1, raised before any data is processed.
3. Casts: value or NULL; a failure is "input NOT NULL and output NULL". String inputs go
   through the regex grammar of `silver_types.py` first; never rely on DuckDB's cast
   leniency. A cast failure is never dropped silently (filters cannot remove it).
4. `rows_in = rows_filtered + rows_deduplicated + rows_rejected + rows_out`, always.
5. No data is written when the job fails; overwrite deletes old files only after all new
   files (target, quarantine and stored results) are written; append never deletes.
   A gate failure still stores its results; status `error` stores none.
6. No downloads at run time: no DuckDB extension is used; all I/O is pyarrow.
7. Hidden working columns start with `__s_`; bronze columns with that prefix are refused.
8. Unit tests never touch a network service. Anything that does goes in `tests/integration`.
9. S3 endpoint/region/plain-http: job `s3` keys win, unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (S3 paths only, resolved at parse time; spec "S3 settings from the environment"). `tests/unit/test_s3_env.py` covers the precedence.

## How to

- **Add a curation step**: key + validation in `spec.py` (`_TRANSFORM_KEYS`, dataclass),
  schema checks in `PlanBuilder` (`plan.py`), SQL in `sqlgen.py`, wire it at the right level in
  `StageQuery` (`pipeline.py`) (step order of the spec), a test in `test_pipeline.py`, a row in the
  spec and README. Then the same in the Spark/Rust engines and a case in
  [silver_conformance](../../silver_conformance/README.md).
- **Add a quality rule type**: `RULE_TYPES`/`_RULE_KEYS` + a method in `RuleParser.parse` (default name),
  literal checks in `plan._check_rule`, predicate in `sqlgen.violation` (must be TRUE/FALSE,
  never NULL; NULL input passes except for `not_null`), unit tests, spec table.
- **Add a target type**: `silver_types.KINDS` + `parse_type`, `plan.SUPPORTED_CASTS` and
  `output_kind`, `sqlgen.sql_type` / `_CAST_TEMPLATES` / `_CANONICAL_TEMPLATES`, `silver_types.LiteralConverter`, `writer.normalise_schema` if the
  Arrow type needs normalising, tests in `test_casts.py`.
- **Add an engine option**: `engine_options.OPTIONS`, use it in `Pipeline._connect` or the
  writer, a test, the README table.
- **Bump DuckDB/pyarrow**: change the pins, `uv lock`, `make lint test-unit test-integration image test-image`.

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
