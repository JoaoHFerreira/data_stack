# AGENTS.md: processors/spark/bronze

Instructions for AI coding agents working in this folder. People: read [README.md](README.md).

## Purpose

The Spark implementation of the bronze job spec ([../../BRONZE_JOB_SPEC.md](../../BRONZE_JOB_SPEC.md)):
read a PostgreSQL / MySQL table or query over JDBC with PySpark in local mode and write it
as Parquet to local disk or S3. Airflow starts the image (`kubernetes_pod`); everything
else happens here. The DuckDB (`../../duckdb/bronze`) and Rust (`../../rust/bronze`)
processors implement the same contract: keep behaviour aligned with them.

## Layout

```
processors/spark/bronze/
├── AGENTS.md                  this file
├── README.md                  user documentation (options, types, deployment)
├── Dockerfile                 image spark-bronze (JRE from eclipse-temurin, python slim, jars baked in)
├── Makefile                   lint / test-unit / test-integration / image / test-image / clean (+ venv, jars)
├── pyproject.toml             package metadata, ruff, mypy, pytest config
├── .flake8                    complexity plugins only (CCR001, ECE001); ruff does the rest
├── requirements.txt           pinned runtime deps (pyspark 4.3.0, py4j, PyYAML) used by the image
├── requirements-dev.txt       pinned lint/test deps
├── jars.lock                  JDBC drivers + hadoop-aws + AWS SDK bundle, with sha256
├── scripts/fetch_jars.py      downloads/verifies jars.lock; on 429/5xx tries Google's mirror, then waits and retries (stdlib only; used by Dockerfile and `make jars`;
│                              spark/silver has an identical copy: change both)
├── src/spark_bronze/
│   ├── __init__.py            version
│   ├── __main__.py            `python -m spark_bronze`
│   ├── cli.py                 argparse, exit codes, stdout reservation, result/error line
│   ├── errors.py              JobValidationError (2) / JobRuntimeError (1), describe() for Java errors
│   ├── fields.py              strict typed access to a job mapping (unknown keys, suggestions)
│   ├── job.py                 job spec v1: load YAML/JSON, validate, dataclasses, password lookup, S3 env fallback
│   ├── spark_options.py       engine_options.spark: dataclass + validation
│   ├── storage.py             target path parsing (s3:// -> s3a://), FileSystem protocol, Hadoop FS via py4j
│   ├── session.py             spark_conf() (pure) and build_session()
│   ├── jdbc.py                py4j JDBC client: column metadata and MIN/MAX bounds
│   ├── dialects/
│   │   ├── __init__.py        registry by source.type
│   │   ├── base.py            Dialect ABC, ColumnInfo, identifier/relation helpers
│   │   ├── postgres.py        URL, properties, init statement, type overrides
│   │   └── mysql.py           URL, properties, init statement, type overrides
│   ├── reader.py              JDBC options, customSchema merge, partitioning (incl. range predicates)
│   ├── metadata.py            _ingested_at / _source
│   ├── writer.py              staging write, final names, overwrite/append/error_if_exists commit
│   ├── columns.py             column names and types of the result line
│   ├── run_log.py             the record of a run (run_log.path)
│   ├── runner.py              one run: session -> read -> write -> RunResult
│   └── log4j2.properties      JVM logging: warnings only, stderr
└── tests/
    ├── conftest.py            puts src on sys.path; skips collection without pyspark
    ├── unit/                  no DB / S3 / Docker / JVM (make test-unit)
    │   ├── conftest.py        job_doc() factory
    │   ├── test_job_validation.py
    │   ├── test_dialects_and_options.py
    │   ├── test_session_and_storage.py
    │   ├── test_writer_commit.py   commit logic on a pathlib FileSystem
    │   ├── test_cli.py
    │   ├── test_columns_and_run_log.py
    │   └── test_fetch_jars.py
    └── integration/           real services, CLI as a subprocess (make test-integration / test-image)
        ├── conftest.py        marks everything `integration`, re-exports fixtures
        ├── spark_bronze_it.py service config (TEST_* env), DB/S3 fixtures, run_cli, readers
        ├── test_run_log.py    real Spark with a DataFrame in place of the database (local and S3)
        ├── test_postgres.py
        ├── test_mysql.py
        ├── test_s3.py
        └── test_image.py      marker `docker`: runs the built image
```

## Commands

```bash
cd processors/spark/bronze
make venv                 # .venv from requirements-dev.txt (uses uv when present)
make jars                 # .jars/ from jars.lock (sha256-checked)
make lint                 # ruff check + ruff format --check + mypy --strict (src) + flake8 (docs/code-style.md)
make test-unit            # < 1 s, no services
make test-integration     # needs Postgres/MySQL (TEST_PG_*, TEST_MYSQL_*); starts moto on 9101 unless TEST_S3_ENDPOINT
make image                # spark-bronze:dev; IMAGE_REGISTRY, IMAGE_TAG, DOCKER_BUILD_ARGS, BUILD_CA
make test-image           # the image against the same services (build it first; CI's image job)
make clean
```

On a shared/sandboxed machine keep venv and jars outside the repo:
`make test-integration VENV=/tmp/x/venv JARS_DIR=/tmp/x/jars`. Behind the agent proxy:
`make image DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY" BUILD_CA=/root/.ccr/ca-bundle.crt`.
Run one integration test: `SPARK_BRONZE_JARS=$PWD/.jars .venv/bin/python -m pytest tests/integration/test_mysql.py -k tinyint`.

## Invariants: do not break

- Code style is [docs/code-style.md](../../../docs/code-style.md), enforced by `make lint`
  (ruff rule set + mccabe 10 + PLR1702 3, flake8 CCR001 12 / ECE001 7, line length 110).
  Fix findings by refactoring; the only ignores are `TRY003` (messages are the result-line
  contract), and `PLR2004` / `PLR0913` / `PLR0917` in tests (literal counts, pytest fixtures),
  each with its reason in `pyproject.toml`. Per-line `noqa: BLE001` only where a broad catch
  is the point (cleanup or close must never hide the original error, JVM may be gone, any
  `custom_schema` parse failure is an invalid job), with the reason on the line.
- CLI: exactly one of `--job` / `--job-json`; exit 0 / 1 / 2; **stdout holds only the
  result line** (`reserve_stdout()` points fd 1 at stderr before the JVM starts). Logs on stderr.
- Exit 2 happens before any I/O: validation lives in `job.py` / `spark_options.py` /
  `fields.py` and must stay JVM-free. Unknown keys are errors everywhere except other
  engines' entries in `engine_options`.
- Result keys `status, engine, layer, rows, target, files, started_at, finished_at,
  run_id, ingested_at, columns`; `files` relative to `target.path`; timestamps `YYYY-MM-DDTHH:MM:SSZ`.
- The run record (`run_log.path`) must hold no value of a row, because records
  are kept: no `files` (hive folders) and no record for a failed run (database errors quote rows).
  It is written last, and its failure is only a warning.
- File names `part-<5 digits>-<run id>.parquet`, numbered over the run; staging under
  `<target>/_tmp-spark-bronze-<run id>/` (must start with `_`), always removed.
- overwrite deletes old files only after all new files are moved; a failed move rolls back.
  append never touches existing files; error_if_exists checks before reading the source.
- Types: JVM and Spark session in UTC; `preferTimestampNTZ=true` (naive timestamps stay
  naive); `outputTimestampType=TIMESTAMP_MICROS`; `readSideCharPadding=false`; dialect
  overrides (time → string, decimal p>38 → string, MySQL BIT(n) → bigint, YEAR → smallint).
- `_ingested_at` is one UTC value per run; `_source` is `<type>://<host>:<port>/<db>/<table|query>`.
- Credentials never in the job: password from `password_env`, S3 from the AWS default chain.
- The source is read once (row count via `Observation`, not `count()`).
- Sessions are read-only and in UTC unless the job overrides `session_init_statement`.
- `hadoop-aws` in `jars.lock` must equal the Hadoop bundled in pyspark (a unit test checks it).
- `spark.hadoop.fs.file.impl=RawLocalFileSystem` only for local targets (S3A needs the checksummed one).
- S3 endpoint/region/plain-http: job `s3` keys win, unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (S3 paths only, resolved at parse time; spec "S3 settings from the environment"). Unit tests clear these variables.

## How to

- **Add a source database**: write `dialects/<name>.py` (subclass `Dialect`: `name`,
  `default_port`, `driver_class`, `jdbc_scheme`, `quote`, `default_properties`,
  `session_init_statement`, `override_for`), register it in `dialects/__init__.py`, add
  the driver to `jars.lock` (`python3 scripts/fetch_jars.py --lock jars.lock --print-sha256`),
  add unit tests for URL/properties/overrides and an integration test with a many-types
  table, and a type table in README.md. `source.type` choices come from the registry.
- **Add an engine option**: add the key to `SPARK_OPTION_KEYS` and the field to
  `SparkOptions`, parse/validate it in `parse_spark_options`, use it in `reader.py` /
  `session.py` / `writer.py`, add a unit test (valid + invalid), document it in the
  README table. Never read an option that is not validated.
- **Upgrade Spark** (together with `../silver`, same pins): bump `pyspark` in requirements.txt and
  pyproject; in `jars.lock` set `hadoop-aws` to the bundled Hadoop version, and take the AWS SDK
  bundle (that version or a later 2.x) and `analyticsaccelerator-s3` from that Hadoop's
  `hadoop-project` pom; refresh hashes; read the Spark and PySpark migration guides; run all
  suites and `processors/silver_conformance` with `ENGINES=spark`; check the netty line in
  `ci/trivyignore`. Dependabot only moves `pyspark`, so its pull request fails the
  `hadoop-aws` unit test until the jars follow.
- **Change a type rule**: `override_for` in the dialect + unit test + integration assertion + README table.

## Gotchas

- Spark JDBC cannot partition on `timestamp_ntz`, so date/timestamp bounds become range
  predicates (`reader.range_predicates`); numeric bounds use Spark's own partitioning.
- `dialect.relation()` gives a query its own alias (`spark_bronze_query`). Never add a second one after it: until 2026-12-29
  `partition_column` with `source.query` failed because of that. `test_parallel_read_with_computed_bounds` reads both ways.
- `spark.driver.memory` / classpath only apply when the JVM starts: they are passed through
  the session builder before `getOrCreate()`, so never create a SparkSession earlier.
- The jars go on `spark.driver.extraClassPath` (not `spark.jars`) so `DriverManager` in
  `jdbc.py` and Hadoop's FileSystem loader see them.
- MySQL streams only with `useCursorFetch=true`; without it Connector/J buffers the whole result.
- Spark writes one file per task even when empty; an empty partitioned result writes nothing.
- Each CLI run starts a JVM (~5 s): integration tests run the real CLI, so keep their
  number reasonable and reuse tables (module-scoped fixtures).
- Test file names must stay unique across processors only if someone runs `pytest` from
  the repo root; `make` targets always run from this folder.
- The image is large (2.6 GB on disk) mostly because of the AWS SDK bundle (~640 MB) required by hadoop-aws.
