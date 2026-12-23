# AGENTS.md: processors/spark/silver

Instructions for AI coding agents. Human docs: [README.md](README.md). Contract:
[processors/SILVER_JOB_SPEC.md](../../SILVER_JOB_SPEC.md). Repo conventions:
[docs/component-contract.md](../../../docs/component-contract.md). Sibling engine whose
behaviour this one must match: [processors/duckdb/silver](../../duckdb/silver/AGENTS.md).

## Purpose

A CLI image that curates one bronze Parquet dataset into silver following the shared
silver job spec, with PySpark 4.3.0 in local mode (one JVM per pod). Spark reads and
writes the Parquet data; Hadoop's FileSystem API (py4j) lists, renames and deletes files
on local disk and S3 (S3A). Airflow starts it as a pod; it never runs inside Airflow.

## Layout

```
processors/spark/silver/
├── AGENTS.md / README.md
├── Dockerfile                 # python:3.12-slim-bookworm + Temurin JRE 21 copied in; jars baked in; uid 10001
├── .flake8                    # flake8 only for CCR001 (cognitive <= 12) and ECE001 (expression <= 7)
├── Makefile                   # venv, jars, lint (ruff, mypy, flake8 with pinned plugins), test-unit, test-integration, image, test-image, smoke, clean
├── pyproject.toml             # setuptools; ruff/mypy rules identical to duckdb/silver (docs/code-style.md); pytest markers
├── requirements.txt           # runtime pins for the image: pyspark 4.3.0, py4j, PyYAML, pyarrow (unsigned rewrite)
├── requirements-dev.txt       # + pytest, ruff, mypy, boto3, moto[server]
├── jars.lock                  # hadoop-aws 3.5.0, AWS SDK bundle 2.61.4, analyticsaccelerator-s3 1.3.1 + sha256
├── scripts/fetch_jars.py      # stdlib downloader/verifier (identical copy of spark/bronze's, where it is tested)
├── examples/orders.yaml       # full job, used by tests/integration/test_cli.py
├── src/silver_spark/
│   ├── cli.py                 # SilverCommand: argparse (errors -> exit 2), stderr logging, JSON result line; main(stop_session=)
│   ├── errors.py              # COPY of duckdb/silver: InvalidJobError(2) / JobRuntimeError(1) / QualityGateError(1)
│   ├── spec.py                # COPY (engine-neutral): strict job parsing, options_validator
│   ├── engine_options.py      # ENGINE, OPTIONS: what engine_options.spark takes; imports no Spark (make -C airflow check-pipelines)
│   ├── silver_types.py        # COPY (engine-neutral): types, regex grammars, literal conversion
│   ├── naming.py              # COPY (engine-neutral): snake_case, partition escaping
│   ├── plan.py                # COPY (engine-neutral): job vs bronze schema, all schema checks
│   ├── results.py             # COPY (engine-neutral): the file quality.results keeps of a run
│   ├── run_log.py             # COPY (engine-neutral): the file run_log keeps of a run
│   ├── sqlgen.py              # Spark SQL per step (port of duckdb sqlgen: cast/canonical template tables, DateTimeParseSql, SubnormalText) + portable_sql() bridge
│   ├── session.py             # spark_conf() (pure, unit-tested) and build_session(); per-bucket S3A conf (S3ABucketSettings)
│   ├── storage.py             # Hadoop FS over py4j: list (skip _/.), rename, delete, copy to/from local; pure data_files()
│   ├── parquet_types.py       # footer scan (parquet-hadoop): ns timestamps -> nanosAsLong + rounded DIV 1000; uint restore via pyarrow (UnsignedRestorer)
│   ├── writer.py              # pure: final_names (staging -> part-NNNNN-<run>.parquet), commit rules
│   ├── pipeline.py            # StageQuery (steps 1-5 SQL) + Pipeline: views + persist: stage -> eval -> dedup -> unique -> gates -> write/merge
│   └── log4j2.properties      # JVM logs: warn+ on stderr
└── tests/
    ├── helpers.py             # bronze() (pyarrow), run() in-process (shared JVM), job() adds spark cores=2/1g
    ├── unit/                  # no JVM/S3/Docker: spec, types, naming, sqlgen text, session conf, writer/storage rules, CLI exit 2, jars.lock vs pyspark's Hadoop
    └── integration/           # need a JVM
        ├── conftest.py        # TZ=UTC, shared SparkSession (stopped at the end), moto on 9104 or TEST_S3_ENDPOINT
        ├── test_casts.py      # every cast rule + canonical text, as Spark SQL (port of duckdb unit/test_casts)
        ├── test_pipeline.py   # every step/mode (port of duckdb unit/test_pipeline, same expectations) + Spark-only cases
        ├── test_s3.py         # CLI subprocess on S3: merge, quarantine, partitions, staging cleanup, errors
        ├── test_cli.py        # console script + examples/orders.yaml; exit 1/2 cases
        └── test_docker.py     # image end-to-end on local disk and on S3 (marker docker; make test-image)
```

The modules marked COPY must stay byte-identical to `processors/duckdb/silver/src/silver_duckdb/` apart from the
package name; change them in both engines together (`diff <(sed s/silver_duckdb/silver_spark/
../../duckdb/silver/src/silver_duckdb/plan.py) src/silver_spark/plan.py`).

## Commands

```bash
S=/tmp/<scratch>                          # keep venv and jars out of the repo
make venv jars VENV=$S/ss-venv JARS_DIR=$S/ss-jars
make lint             VENV=$S/ss-venv     # ruff check + format --check + mypy + flake8 (uvx, pinned plugins)
make test-unit        VENV=$S/ss-venv     # < 1 s
make test-integration VENV=$S/ss-venv JARS_DIR=$S/ss-jars   # ~2 min; starts and stops moto on 9104 unless TEST_S3_ENDPOINT
make image BUILD_CA=/root/.ccr/ca-bundle.crt DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY"
make test-image       VENV=$S/ss-venv     # needs the image (else it fails) and S3; CI's image job
make smoke
```

In this sandbox the shell has `AWS_ACCESS_KEY_ID=proxy-injected`; the S3 tests pass their
own `test` keys to the subprocesses, so run them as is. `SILVER_MOTO_PORT` moves moto to another port,
`MAVEN_REPOSITORY` makes `make jars` use a mirror. Keep Spark small on shared
machines: tests use `cores: 2`, `driver_memory: 1g`.

## Invariants: do not break

0. Code style is [docs/code-style.md](../../../docs/code-style.md), enforced by `make lint`
   (ruff rule set + mccabe 10 + PLR1702 3, flake8 CCR001 12 / ECE001 7, line length 110),
   the same configuration as duckdb/silver. Fix findings by refactoring; the only ignores
   are `TRY003` (messages are the result-line contract) and `PLR2004` in tests, each with
   its reason in `pyproject.toml`. A refactor must not change the generated SQL.
1. The spec is the contract; this engine must give the same rows, types, `_record_hash`,
   counts and file layout as duckdb/silver. `tests/integration/test_pipeline.py` keeps the
   DuckDB expectations verbatim: when one fails, fix the engine, not the expectation.
2. Validation happens before the JVM starts (exit 2 in < 1 s); schema checks (`plan.py`)
   before any data is processed (exit 1).
3. Session settings that the SQL relies on: `ansi.enabled=false` (TRY semantics),
   `caseSensitive=true`, `partitionColumnTypeInference.enabled=false`, session/JVM time zone
   UTC, `outputTimestampType=TIMESTAMP_MICROS`. Do not let `engine_options.spark.conf`
   examples override them.
4. String casts go through the regex grammar first; never rely on Spark's cast parser.
5. All job SQL goes through `sqlgen.portable_sql()` (backslash literals, `VARCHAR`), all
   generated literals through `sqlgen.lit()` (doubles backslashes and quotes).
6. Output columns are wrapped in `CASE WHEN <severity> < 0 THEN NULL ELSE ... END` so that
   every Parquet field is nullable; keep that when adding audit columns.
7. Write order: staging prefix → rename to final names → (target, quarantine and
   stored results done) → delete replaced files → delete staging. On failure delete the run's
   new files. Append never deletes. A gate failure still stores its results; status `error`
   stores none. The results path is one of `session.locations`: S3A needs its bucket's settings.
8. No downloads at run time: jars are baked into the image and verified by sha256.
9. Unit tests never start a JVM or touch a network service.
10. S3 endpoint/region/plain-http: job `s3` keys win, unset ones fall back to `AWS_ENDPOINT_URL_S3` → `AWS_ENDPOINT_URL`, `AWS_REGION` → `AWS_DEFAULT_REGION`, `AWS_ALLOW_HTTP` (S3 paths only, resolved at parse time; spec "S3 settings from the environment"). `tests/unit/test_s3_env.py` covers the precedence.
11. `hadoop-aws` in `jars.lock` equals the Hadoop bundled with the installed pyspark (the `hadoop-client-api-*` jar in `pyspark/jars`). `tests/unit/test_jars_lock.py` checks it in `make test-unit` and fails with the fix in its message. Same rule as `processors/spark/bronze`; the two components do not import each other.

## How to

- **Add a curation step / rule type / target type**: first in the spec and duckdb/silver
  (see its AGENTS.md), copy the neutral modules here, then the Spark SQL in `sqlgen.py`,
  wiring in `pipeline.py`, and port the new DuckDB tests to `tests/integration`.
- **Add an engine option**: `engine_options.OPTIONS`, use it in `session.spark_conf` (test in
  `tests/unit/test_session.py`) or the writer, README table.
- **Bump Spark/Hadoop**: together with `../bronze`, steps in its [AGENTS.md](../bronze/AGENTS.md)
  ("Upgrade Spark"), then `make lint test-unit test-integration image test-image`.
  `tests/unit/test_jars_lock.py` in `test-unit` catches a hadoop-aws that does not match.

## Gotchas

- `spark.sql.parser.escapedStringLiterals=true` would fix backslashes but breaks `''`
  quoting; that is why `portable_sql()` exists.
- `CAST(decimal AS STRING)` prints `1E-7` for small values; canonical text uses
  `format_number(x, scale)` with commas removed.
- Java `format_string('%.14e', x)` pads the shortest digits with zeros (`Double.MIN_VALUE` ->
  `4.90000000000000e-324`), which is not correctly rounded; `sqlgen.subnormal_sci` handles
  subnormals from `reflect('scala.math.BigDecimal', 'exact', x)`. Normal doubles are fine.
- `spark.sql.legacy.parquet.nanosAsLong` is a session setting: `read()` turns it on only when
  a footer has a NANOS column (it then stays on for the process, harmless for later reads).
- `FileSystem.copyToLocalFile` fails on `RawLocalFileSystem` (ClassCastException); use
  `FileUtil.copy` with both filesystems.
- Spark only accepts `VARCHAR(n)`; the portable subset writes `VARCHAR`.
- `DataFrame.to(schema)` does not relax nullability; hence invariant 6.
- PySpark returns timestamps as naive datetimes in the Python process time zone: the test
  conftest sets `TZ=UTC`.
- Static settings (jars, driver memory) apply only to the first session of a process; the
  in-process tests share one session, so `build_session` also pushes the `spark.hadoop.*`
  keys of each job into the live Hadoop configuration.
- `RawLocalFileSystem` (no `.crc` files) is only used when no path is on S3; S3A buffers
  uploads through the checksummed local filesystem.
- deb.debian.org and ghcr.io blobs are blocked in the sandbox: the Dockerfile needs no apt
  package (the JRE is copied from the Temurin image).
