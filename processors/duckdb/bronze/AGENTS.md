# AGENTS.md: processors/duckdb/bronze

Instructions for AI coding agents. Human docs: [README.md](README.md). Contract:
[processors/BRONZE_JOB_SPEC.md](../../BRONZE_JOB_SPEC.md).

## Purpose

A CLI image that copies one PostgreSQL/MySQL table or query to Parquet (local or S3) with
DuckDB, following the shared bronze job spec. Airflow starts it as a pod; it never runs
inside Airflow.

## Layout

```
processors/duckdb/bronze/
├── AGENTS.md / README.md
├── Dockerfile                 # multi-stage; uv from PyPI; extensions baked in; non-root
├── Makefile                   # lint, test-unit, test-integration, image, test-image, smoke, clean
├── .flake8                    # complexity plugins only (CCR001, ECE001); ruff does the rest
├── pyproject.toml / uv.lock   # httpfs pinned exactly (it sets the DuckDB version) + the other wheels
├── src/duckdb_bronze/
│   ├── cli.py                 # BronzeCommand: argparse, exit codes 0/1/2, logging to stderr with redaction, JSON result line
│   ├── config.py              # strict job parsing (unknown keys, duplicate keys) -> frozen dataclasses
│   ├── errors.py              # BronzeError / JobValidationError hierarchy -> exit codes
│   ├── runner.py              # run(job) -> BronzeRun: extract -> staging -> publish (rename) -> overwrite cleanup
│   ├── engine.py              # DuckDB connection with engine_options applied
│   ├── extensions.py          # install (build time) / verify / load (run time); duckdb-bronze-extensions CLI
│   ├── sql.py                 # identifier/literal quoting (Postgres and MySQL); all SQL text goes through it
│   ├── projection.py          # per-column casts so types follow the spec, metadata columns
│   ├── sources/{base,postgres,mysql}.py  # ATTACH / *_query scans per database
│   ├── storage/{base,local,s3}.py        # list / move / delete for local paths and S3 (boto3)
│   ├── run_log.py             # the record of a run (run_log.path)
│   ├── writer.py              # ParquetWriter: COPY ... TO (FORMAT parquet) into staging, file splitting, final names
│   └── redact.py              # strips passwords from log lines and errors
└── tests/
    ├── unit/                  # no DB, no S3, no Docker
    └── integration/           # real Postgres/MySQL + S3 (moto or TEST_S3_ENDPOINT); test_docker.py runs the image
```

## Commands

```bash
export UV_PROJECT_ENVIRONMENT=/tmp/<scratch>/venv   # optional: keep the venv out of the repo
make lint               # ruff check + ruff format --check + mypy (strict on src) + flake8 (docs/code-style.md)
make test-unit
make test-integration   # needs TEST_PG_* / TEST_MYSQL_* (defaults: localhost, test/test)
make image              # sandbox: DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=/root/.ccr/ca-bundle.crt"
make test-image         # smoke of the built image, then PostgreSQL and MySQL jobs run in it; fails without one;
                        # needs the integration services and Docker host networking; CI, CD and releases
```

## Invariants: do not break

0. Code style is [docs/code-style.md](../../../docs/code-style.md), enforced by `make lint`
   (ruff rule set + mccabe 10 + PLR1702 3, flake8 CCR001 12 / ECE001 7, line length 110).
   Fix findings by refactoring; the only ignores are `TRY003` (messages are the result-line
   contract), and `PLR2004` / `PLR0913` / `PLR0917` in tests (literal counts, pytest fixtures),
   each with its reason in `pyproject.toml`. Per-line `noqa` only for `B027` (optional storage
   hooks) and one `BLE001` (best-effort S3 cleanup), with the reason on the line.
1. The spec is the contract: CLI flags, exit codes, the last-stdout-line JSON, file names
   `part-NNNNN-<uuid>.parquet`, metadata columns, modes. A change there goes into
   `BRONZE_JOB_SPEC.md` first and then into all three engines.
2. Validation happens before any I/O and reports every problem with its key path (exit 2).
3. Overwrite is safe: write to a hidden staging prefix, publish, and delete old files
   only after the new ones are in place.
4. No downloads at run time: extensions come from the image (`autoinstall` / `autoload`
   off, signatures checked).
5. `duckdb` and the three `duckdb-extension-*` wheels are one version (`tests/unit/test_extension_versions.py`).
   The only exact pin is `duckdb-extension-httpfs`, whose wheel requires its own DuckDB version; the other
   three are `>=` and follow in `uv.lock`. Never drop their lower bounds: old extension wheels name no DuckDB
   version, so uv would pick them.
6. Passwords never reach logs or error messages (`redact.py`); they come only from the
   env var named in `password_env`.
7. Unit tests never touch a network service. Anything that does goes in `tests/integration`.
8. The run record holds no value of a row, because records are kept: no `files` (hive folders)
   and no record for a failed run (database errors quote rows). It is written last, and its
   failure is only a warning.
9. S3 endpoint/region/plain-http: job `s3` keys win, unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (S3 paths only, resolved at parse time; spec "S3 settings from the environment"). Unit tests clear these variables.

## How to

- **Add a source database**: a module in `sources/` implementing the `base.Source`
  abstract class, the type rules in `projection.py`, the `type` choice and default port in
  `config.py`, unit tests for the SQL, an integration test, then a README type-mapping
  table and the spec's `source.type` list.
- **Add an engine option**: field on `DuckDBOptions` + parsing in `config.py`
  (validated, with a hint), use it in `engine.py` / `writer.py`, a unit test, a row in the
  README options table.
- **Bump DuckDB**: change the `duckdb-extension-httpfs` pin, `uv lock --upgrade-package
  duckdb-extension-httpfs`, `make test-unit test-integration image test-image`. Dependabot does the same: its entry
  for this folder watches httpfs and ignores the other three. A new DuckDB can be out for weeks without its
  extensions on PyPI; bronze then stays behind silver and gold until they are published.

## Gotchas

- extensions.duckdb.org is blocked in this repository's sandbox; the PyPI wheels are the
  supported route.
- GHCR blob downloads are blocked in the sandbox too, so the Dockerfile installs uv
  with pip instead of `COPY --from=ghcr.io/astral-sh/uv`.
- PostgreSQL `numeric` without precision and MySQL `DECIMAL` with p > 38 become exact
  strings: decimal128 cannot hold them losslessly.
- MySQL `TINYINT(1)` stays int8 unless `mysql_tinyint1_as_boolean` is set.
- The image is about 725 MB. A slimmer image (dropping boto3 for httpfs-only object
  operations) is a known improvement, not done yet.
