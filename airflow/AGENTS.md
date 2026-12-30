# AGENTS.md — airflow/

Instructions for AI coding agents working in this folder. Human docs: [README.md](README.md)
(reference) and [DAG_DEVELOPMENT_GUIDE.md](DAG_DEVELOPMENT_GUIDE.md) (workflow).

## Purpose

Airflow is **only the orchestrator** of the data stack. All DAGs are generated from YAML by
a single DAG file; all operator logic lives in one operator factory. Processing happens in
container images (`processors/`, `cdc/`) started by `kubernetes_pod` (or `docker`) tasks.

## Layout

```
airflow/
├── AGENTS.md                      # this file
├── README.md                      # reference: YAML format, operator types, testing
├── DAG_DEVELOPMENT_GUIDE.md       # workflow: image → kind → secrets → YAML → run → cloud
├── Makefile                       # lint / test-unit / test-integration / image / clean (+ airflow-venv)
├── check_pipelines.py             # make check-pipelines: command line, exit codes, --json
├── pipeline_check/                # its code: jobs.py (asks the processors), pipeline.py, waiting.py (schedule.tables), repository.py, templates.py, credentials.py
├── jobs/portal_reader.py          # makes the user with which the data portal reads runs; the airflow chart runs it
├── compose.test.yml               # overrides for test-compose: no published port, quicker health checks
├── test_waiting.py                # make test-waiting: a real scheduler, and pipelines that wait for tables
├── test_compose.sh                # make test-compose: the stack from a copy of this folder, with an empty home
├── docker-compose.yml             # Airflow 2.11.0 (CeleryExecutor) + Postgres + Redis; kubernetes_default connection
├── .env.example                   # settings of the compose stack: login, user of the containers, kubeconfig
└── dags/
    ├── generate_dags.py           # THE ONLY DAG FILE: registers build_all(domains/) in globals()
    ├── .airflowignore             # regexp: ^dag_factory, ^domains (never parsed as DAG files)
    ├── dag_factory/
    │   ├── __init__.py
    │   ├── config.py              # discover/load/validate YAML → PipelineSpec; no Airflow import
    │   ├── tables.py              # the table that a task writes, from its job; no Airflow import
    │   ├── operator_factory.py    # OperatorFactory registry + one builder per operator type
    │   └── builder.py             # build_dag(spec), build_all(dir, strict)
    └── domains/
        └── commerce/              # examples on the OLTP simulator (k8s/RUNTIME_CONTRACT.md names)
            ├── _defaults.yaml     # start_date, tags, max_active_runs: 1, default_args
            ├── lake_daily.yaml    # bronze (duckdb/spark/rust) -> silver (same engines) -> gold, --job-json; check_columns
            ├── gold/              # the query of each gold table, included in its job
            ├── cdc_apply.yaml     # cdc-applier --once (paused; ConfigMap cdc-applier-jobs, ns cdc)
            ├── cdc_maintenance.yaml  # cdc-applier --maintenance nightly (paused)
            └── live_checks.yaml   # quality-checks nightly, after the maintenance (paused)
```

Tests: `tests/dag_factory/` and `tests/pipeline_check/` at the repository root; what each file tests is in
[tests/AGENTS.md](../tests/AGENTS.md).

`commerce__lake_daily` also runs for real on kind in [e2e/](../e2e/AGENTS.md): a change to its tables,
its `drop` rules or its images can need a change there (`make -C e2e test-unit` says so).

## Commands

Targets from [docs/component-contract.md](../docs/component-contract.md):

```bash
make -C airflow lint              # ruff + flake8 (docs/code-style.md; py39 target) on the Python code and its tests + compose syntax
make -C airflow check-pipelines   # one line per mistake in the pipelines; FILE=dags/domains/<domain>/<pipeline>.yaml for one
make -C airflow test-unit         # check-pipelines, tests/dag_factory, tests/pipeline_check; DAG-building tests too if the Airflow venv exists
make -C airflow airflow-venv      # once: Airflow 2.11.0 on Python 3.12 in .venv-airflow (as in the image)
make -C airflow test-integration  # test-compose, test-waiting, then parse the DAGs inside apache/airflow:2.11.0; fails on import errors
make -C airflow test-compose      # docker-compose.yml on an empty database: healthy, writes nothing outside, finds the kubeconfig
make -C airflow test-waiting      # a real scheduler: `schedule: {tables: [...]}` starts a run after all tables, never for a failed task
```

Variables of these targets, for another version or a virtual environment elsewhere: `AIRFLOW_VERSION`,
`AIRFLOW_PYTHON`, `AIRFLOW_IMAGE`, `AIRFLOW_VENV`, `PYTEST_ARGS`. The versions in `docker-compose.yml` and in the
airflow chart are written there, not read from the Makefile. Two runs of `test-compose` on one machine need different
names in `COMPOSE_TEST_PROJECT`.

The same, by hand:

```bash
# from the repository root
uv run pytest tests/dag_factory                      # config tests; builder tests skip

# full suite against Airflow 2.11.0 / Python 3.12 (the image's versions)
uv venv --python 3.12 .venv-airflow
VIRTUAL_ENV=.venv-airflow uv pip install "apache-airflow==2.11.0" \
  apache-airflow-providers-cncf-kubernetes apache-airflow-providers-docker pytest \
  -c https://raw.githubusercontent.com/apache/airflow/constraints-2.11.0/constraints-3.12.txt
AIRFLOW_HOME=$(mktemp -d) .venv-airflow/bin/python -m pytest tests/dag_factory

# against the real image
docker run --rm -v "$PWD/airflow/dags:/opt/airflow/dags:ro" apache/airflow:2.11.0 \
  bash -c 'airflow db migrate >/dev/null && airflow dags list && airflow dags list-import-errors'

docker compose -f airflow/docker-compose.yml config -q  # compose syntax
```

## Invariants — do not break

1. **One DAG file.** Never add another `.py` DAG under `dags/`. New pipelines are YAML in
   `dags/domains/<domain>/<pipeline>.yaml`. The dag_id is always `<domain>__<pipeline>`.
2. **Airflow does not process data.** No pandas/spark/duckdb in Airflow, no heavy
   `bash` tasks, no `PythonOperator` doing work. Compute = an image run by `kubernetes_pod`
   or `docker`. Don't add processing libraries to `_PIP_ADDITIONAL_REQUIREMENTS`.
3. **All operator logic in `operator_factory.py`.** `config.py` validates structure,
   `builder.py` only assembles. A builder converts what YAML can't express and passes the
   rest through untouched, so Airflow keeps rejecting unknown arguments.
4. **`config.py`, `tables.py` and `operator_factory.py` import without Airflow.** Airflow/provider
   imports go inside builder functions or under `TYPE_CHECKING`.
5. **Python 3.9 syntax** (the oldest Python of the `apache/airflow:2.11.0` images): `from __future__ import
   annotations`, `typing.Dict/List/Tuple` at runtime, no `match`, no `X | Y` outside annotations.
6. **Errors name the file and the task.** Raise `ConfigError` / `OperatorBuildError` with
   that context. `build_all` skips broken files (logged) unless `strict=True`.
   Files with one dag_id (`orders.yaml` and `orders.yml` in a domain) are all skipped, never one picked.
7. **No environment details in pipelines.** Cluster, namespace and in-cluster mode come
   from the `kubernetes_default` connection; the image registry from
   `DAG_FACTORY_IMAGE_REGISTRY`; credentials from Kubernetes secrets (use `optional: true`
   in `env_from` for secrets that only exist in some environments, e.g. MinIO keys).
8. **Code style.** [docs/code-style.md](../docs/code-style.md); the config is the root
   `pyproject.toml` (`[tool.ruff]`, py39 per-file target) and the root `.flake8`. Airflow
   imports stay inside the builders (`PLC0415` is ignored per file for that reason);
   kubernetes_pod shorthands are translated by `_PodArgumentsBuilder` in operator_factory.py.

## How to

- **Rejected rows** (`commerce__lake_daily`): no rule uses `drop`. A silver job that rejects
  rows uses `quarantine`, with path `lake_quarantine_uri` + `/commerce/<table>` and mode
  `overwrite` (the job rereads the whole bronze snapshot, so `append` would repeat rows);
  `test_example_pipelines.py` checks this. Where they are and how to read them: README.md,
  "Rejected rows".
- **Deduplication keys** (`commerce__lake_daily`): the key says when two rows are the same thing, which
  is not always the primary key. `shipment_events` gets a new `event_id` for an event sent twice, so its
  key is `shipment_id`, `event_type`, `event_time`; `order_by: [event_id]` with `keep: earliest` keeps the
  first one received, on every run and engine. The key's columns are in the `not_null` rule.
- **Gold tables**: the query is a file, `domains/<domain>/gold/<table>.sql`, included in the job
  (README.md, "Gold tables"). It follows [docs/business-rules.md](../docs/business-rules.md). Its tests
  are in [processors/duckdb/gold](../processors/duckdb/gold/AGENTS.md), and
  [e2e/](../e2e/AGENTS.md) compares the tables with the source.
- **Unused personal columns** (`commerce__lake_daily`): the bronze job names its columns in `source.query`, so they never leave the source
  (the owner, 2026-12-29). `test_the_personal_columns_that_nothing_uses_never_leave_the_source` names them and allows one personal column in the
  nightly silver tables, `customer_id`. A new column of `orders`, `refunds`, `shipments` or `shipment_events` is therefore not copied and not
  reported by the column check: add it to the query. Before you add one, ask `stack-lineage uses` and the owner.
- **Quality results** (`commerce__lake_daily`): every silver and gold job has
  `quality.results: {path: lake_quality_uri + "/<layer>", run_id: "{{ run_id }}"}`; the same test
  file checks it, so a new silver or gold task needs it too. The jobs of a layer share the directory (the file
  name holds a hash of target and run id). A `duckdb-gold` image from before `quality.results` refuses the job
  (exit 2): deploy images first. `run_id` is what makes a retry replace its result: without
  it, each attempt counts as a run. How to query them: README.md, "Quality results".
- **Checks on live tables** (`commerce__live_checks`): no job and no `--job-json`; the image holds the checks
  ([quality/](../quality/AGENTS.md)). It stores its results next to those of silver and gold, in `quality/live`.
- **Run records** (`commerce__lake_daily`): every job has a `run_log` path
  `_runs/<layer>/commerce/<table>/{{ ts_nodash }}` in the lake bucket, outside the table, because
  `overwrite` deletes what is in it (`test_example_pipelines.py`). An image from before `run_log`
  refuses the job (exit 2): deploy images first. What reads them: [lineage/](../lineage/README.md).
- **New columns** (`commerce__lake_daily`): the task `check_columns` reads the run records of its DAG run. It is
  not a job: its script comes from the ConfigMap `column-check`, and `cmds` replaces the entry point of the image, by
  which `lineage/` knows to skip it. A new silver task goes into its `upstream`, which a test checks. It is a leaf,
  next to `silver_done` and not after it: with `trigger_rule: all_done` it succeeds when a silver job failed.
- A pipeline that waits for tables has its own alert, `PipelineBehindTables`
  ([k8s/charts/observability](../k8s/charts/observability/AGENTS.md)). Its query reads Airflow's dataset tables.
- **Waiting for tables** (`schedule: {tables: [...]}`, README.md): `config.py` puts them in `PipelineSpec.waits_for`,
  `builder.py` makes them Airflow Datasets and gives each task that writes a table its outlet, so a pipeline never
  declares what it writes. The name, `lake://<layer>/<domain>/<table>`, is a contract between the DAGs of one Airflow:
  it holds no Variable, bucket or environment. `tables.py` reads it by rendering the job without Airflow; what it
  cannot read has no outlet and breaks no DAG. `check-pipelines` (`waiting.py`) then says that no pipeline writes it.
  The data portal reads the same key (`portal/server`, `pipelines.py`), and plans its gold tables with it
  (`build_gold.py`).
- **Add a pipeline**: YAML file in the domain folder; run `make -C airflow check-pipelines FILE=...` until it finds nothing,
  then `make -C airflow test-unit`
  (`test_every_pipeline_in_the_repository_is_valid` loads it).
- **Add a table to `lake_daily`**: [the recipe](../docs/recipes/add-a-table.md). The tests compare the pipeline with `analytics/tables`, so
  they have no number of tables to raise. **A gold table**: [its recipe](../docs/recipes/add-a-gold-table.md). **A quality rule**:
  [its recipe](../docs/recipes/add-a-quality-rule.md).
- **Add a domain**: a new folder under `dags/domains/` with a `_defaults.yaml` holding at
  least `start_date`, `tags` and `default_args.owner`.
- **The user of the portal** (`jobs/portal_reader.py`): the chart holds a link to it and runs it as a Job
  ([k8s/charts/airflow](../k8s/charts/airflow/README.md#the-user-of-the-data-portal)). `READS` is the whole list of
  its rights. A right added there is an exposure: ask the owner. Its test, with the real Airflow, is
  `portal/server/integration/test_airflow.py`. It calls the security manager of the FAB provider, so a new major
  version of Airflow needs a look at it.
- **`check-pipelines`** (`pipeline_check/`): it copies no rule and no name. A job goes to `parse_job` of its
  processor, a name comes from `ci/components.toml` or the values of a chart. A new processor image needs a line in
  `_RULES` of `jobs.py` (a test says so), and its rules must import without its engine: that is why the silver
  engines keep `ENGINE` and `OPTIONS` in `engine_options.py`. `_UNKNOWN_KEYS` and `_CHOICE` read the messages of the
  processors: another wording is still shown, but without the nearest name. The Rust jobs are read with the rules of
  DuckDB. What it cannot judge must be a `not checked:` line, never silence. A password never reaches the output.
  It runs in the environment of the root `pyproject.toml`, not in the Airflow image (invariant 2).
- **Add an operator type**: builder + `@OperatorFactory.register("name")` in
  `operator_factory.py`; a test in `test_builder.py`; update
  `test_registry_lists_every_operator_type`; document it in README.md's operator table.
- **Add a value conversion** (a new duration/date key): `DURATION_KEYS` / `DATE_KEYS` in
  `config.py`, plus a test.

## Gotchas

- `airflow-init` replaces the image's entrypoint, so `_AIRFLOW_DB_MIGRATE` and `_AIRFLOW_WWW_USER_CREATE`
  do nothing there, and the image has no `gosu`: the script runs as the Airflow user under
  `set -euo pipefail` and does both steps itself. The scheduler's health server is on port 8974
  (8793 is the workers' log server).
- `docker compose up` writes nothing in the checkout or the home folder, and `test_compose.sh` fails when
  it does. Mount from there only read-only and only what exists: docker creates a missing source as a
  folder that root owns. What Airflow writes goes to a named volume. The test starts the web page and
  the scheduler; the other services share their volumes.
- The kubeconfig is opt-in (`AIRFLOW_KUBECONFIG`, `/dev/null` otherwise) with `create_host_path: false`,
  so a wrong path is an error.
- `LOGNAME` of `airflow-init` is needed when `AIRFLOW_UID` is not the image's user: the service replaces
  the entrypoint that would name the user.
- `build_dag` sets `template_searchpath` to `dags/`. Without it, `include` depends on the file that
  Airflow believes defines the DAG, which is another one in the tests.
- PyYAML silently keeps the last of duplicate mapping keys; tasks are a **list** so
  duplicate task_ids can be detected. Keep it a list.
- `discover` also reads `.yml`. `orders.yaml` and `orders.yml` in one domain have the same dag_id: neither
  is built (rule 6). A domain folder that starts with `.` or `_`, and a file that starts with `_`, are left out.
- `.airflowignore` uses regexp syntax and matches paths **without** a trailing slash
  (`^dag_factory`, not `dag_factory/`).
- The safe-mode heuristic only parses files containing both "airflow" and "dag":
  `generate_dags.py` has them in its docstring; keep them.
- The repository has a top-level `airflow/` folder without `__init__.py`. Without Airflow
  installed, `import airflow` resolves to it as a namespace package, so tests use
  `pytest.importorskip("airflow.models")`, not `importorskip("airflow")`.
- Building a `KubernetesPodOperator` needs no cluster, but `build_pod_request_obj()` does
  (it reads the connection): test the operator attributes instead.
- `catchup` defaults to `false` and `schedule` to `null` in the factory, unlike Airflow.
  Any other DAG argument (`max_active_runs`, `is_paused_upon_creation`, ...) passes
  through from `_defaults.yaml` or the pipeline file.
- `kubernetes_pod` tasks get `DEFAULT_POD_SECURITY_CONTEXT` (runAsNonRoot, seccomp
  RuntimeDefault) and `DEFAULT_CONTAINER_SECURITY_CONTEXT` (no privilege escalation, drop
  ALL) unless the task or the DAG's `default_args` sets `security_context` /
  `container_security_context`; `{}` opts out (for an image that must run as root).
- `volumes:` accept `host_path`, `pvc` or `config_map` (read-only by default) — use a
  ConfigMap for job files, `--job-json` with `{{ var.value.lake_*_uri }}` when the job needs
  per-environment paths.
- Job JSON inside YAML: Jinja only reacts to `{{`; keep JSON braces apart (`{"a": {"b"`).
