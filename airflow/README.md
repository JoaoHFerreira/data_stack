# Airflow: YAML-driven orchestration

Airflow here is **only an orchestrator**. It decides *when* and *in which order* work runs;
the work itself runs in dedicated compute (Kubernetes pods, Docker containers) built from
the processor images under [`processors/`](../processors) and [`cdc/`](../cdc).

There is **one DAG file**. Every DAG is declared in YAML, one folder per domain, and the
**operator factory** turns each YAML task into an Airflow operator.

```mermaid
flowchart LR
    subgraph repo["airflow/dags/"]
        Y1["domains/commerce/cdc_apply.yaml"]
        Y2["domains/commerce/lake_daily.yaml"]
        G["generate_dags.py<br/>(the only DAG file)"]
        subgraph F["dag_factory/"]
            C["config.py<br/>load + validate"]
            O["operator_factory.py<br/>YAML task → operator"]
            B["builder.py<br/>DAG + dependencies"]
        end
    end
    Y1 & Y2 --> C --> B
    O --> B
    G --> B
    B --> D1["DAG commerce__cdc_apply"]
    B --> D2["DAG commerce__lake_daily"]
    D1 & D2 -->|kubernetes_pod / docker| K["Compute: pods and containers<br/>(Spark, DuckDB, Rust, CDC applier, ...)"]
```

## Contents

- [Quick start](#quick-start)
- [Layout](#layout)
- [Writing a pipeline](#writing-a-pipeline)
- [Waiting for tables](#waiting-for-tables)
- [Gold tables](#gold-tables)
- [Rejected rows](#rejected-rows)
- [Quality results](#quality-results)
- [Where a column or a row comes from](#where-a-column-or-a-row-comes-from)
- [Pipeline reference](#pipeline-reference)
- [Operator types](#operator-types)
- [Checking a pipeline](#checking-a-pipeline)
- [Validation and errors](#validation-and-errors)
- [Testing](#testing)
- [Adding an operator type](#adding-an-operator-type)
- [Services](#services)

## Quick start

```bash
cd airflow
cp .env.example .env          # optional: to change the login, the user of the containers or the cluster
docker compose up -d          # Airflow 2.11.0, CeleryExecutor, Postgres, Redis
open http://localhost:8080    # user / password default to airflow / airflow (see .env.example)
```

`airflow-init` prepares the metadata database (`airflow db migrate`) and creates the login, then exits;
the other services wait for it to succeed. If they do not start, `docker compose logs airflow-init`
says why. The first start takes a minute or two more, until `docker compose ps` shows them `healthy`.

The stack writes nothing in the checkout or your home folder: `dags/` is mounted read-only, and the
metadata database and the logs are in named volumes. Read the logs in the web page or with
`docker compose logs`; `docker compose cp airflow-scheduler:/opt/airflow/logs <folder>` copies the files
out. `docker compose down -v` removes the database and the logs.

### The cluster of the pods

The stack starts without a cluster, but `kubernetes_pod` tasks need one. Name your kubeconfig in `.env`:

```bash
AIRFLOW_KUBECONFIG=~/.kube/config
```

and run `docker compose up -d` again. The file is mounted read-only into the containers. Without the
variable the file there is empty, and a pod task fails with a message about the kube config. A path that
does not exist stops `up` with an error, so that Docker does not create a folder in its place.

On Linux the containers read the file with their own user. When only you can read it (`ls -l` shows
`-rw-------`), also put your user number in `.env`: `AIRFLOW_UID=` followed by what `id -u` prints.

Locally the cluster is a [kind](https://kind.sigs.k8s.io/) cluster, which needs one more step for the
network: see [DAG_DEVELOPMENT_GUIDE.md](DAG_DEVELOPMENT_GUIDE.md).

If `~/.kube/config` is an empty folder, an earlier version of this stack made it: remove it with
`rmdir ~/.kube/config`. The same version gave `dags/` to another user; `git status` shows the changed
modes, and `sudo chown -R "$(id -u):$(id -g)" dags && chmod -R u=rwX,go=rX dags` puts them back.

## Layout

```
airflow/
├── dags/
│   ├── generate_dags.py        # the only DAG file: builds every DAG from domains/
│   ├── .airflowignore          # keeps the DAG processor out of dag_factory/ and domains/
│   ├── dag_factory/
│   │   ├── config.py           # finds, loads and validates YAML (no Airflow import)
│   │   ├── tables.py           # which table of the lake a task writes (no Airflow import)
│   │   ├── operator_factory.py # registry of operator types: all operator logic lives here
│   │   └── builder.py          # creates the DAG, its operators and their dependencies
│   └── domains/
│       └── <domain>/           # one folder per domain
│           ├── _defaults.yaml  # optional: settings shared by the domain's pipelines
│           ├── <pipeline>.yaml # one DAG, named <domain>__<pipeline>
│           └── gold/<table>.sql # optional: the query of each gold table
├── check_pipelines.py          # make check-pipelines: what is wrong with a pipeline, before it runs
├── pipeline_check/             # its code
├── test_waiting.py             # make test-waiting: a real scheduler and pipelines that wait for tables
├── jobs/portal_reader.py       # the user with which the data portal reads runs (k8s/charts/airflow)
├── Makefile                    # lint, test-unit, test-integration (see docs/component-contract.md)
├── docker-compose.yml
└── DAG_DEVELOPMENT_GUIDE.md    # step by step: image → cluster → YAML → run
```

## Writing a pipeline

Create `dags/domains/<domain>/<pipeline>.yaml`. Airflow picks it up at the next parse of
`generate_dags.py` (about 30 s); nothing else changes. Names of domains and pipelines have only letters,
digits, `_` and `-`; a file that starts with `_` is not a pipeline. The `sales` pipeline below is a made-up
example; a complete real one is
[commerce/lake_daily.yaml](dags/domains/commerce/lake_daily.yaml).

```yaml
# dags/domains/sales/orders.yaml  →  DAG "sales__orders"
description: Orders from the commerce database to silver
schedule: "@hourly"
params:
  since: "2025-01-01"

tasks:
  - task_id: extract_orders
    operator: kubernetes_pod
    image: duckdb-bronze:latest
    service_account_name: bronze-runner
    arguments: ["--job", "/jobs/sales/orders.yaml"]
    secrets:
      - {secret: db-commerce-bronze-reader, key: password, env: SOURCE_DB_PASSWORD}
    resources:
      requests: {cpu: 500m, memory: 512Mi}

  - task_id: curate_orders
    operator: kubernetes_pod
    image: duckdb-silver:latest
    service_account_name: silver-runner
    arguments: ["--job", "/jobs/sales/orders_silver.yaml"]
    upstream: [extract_orders]

  - task_id: publish
    operator: trigger_dag
    trigger_dag_id: finance__revenue
    upstream: curate_orders
```

Shared settings go in `dags/domains/sales/_defaults.yaml`:

```yaml
start_date: 2025-01-01
tags: [sales]
default_args:
  owner: sales-team
  retries: 2
  retry_delay: 5m
```

The names of images, service accounts and Secrets are in
[RUNTIME_CONTRACT.md](../k8s/RUNTIME_CONTRACT.md#11-example-pipeline-task). Then
[check the pipeline](#checking-a-pipeline).

## Waiting for tables

A pipeline can start when tables are new, in place of at a time:

```yaml
# dags/domains/commerce/gold_returns.yaml
schedule:
  tables:
    - silver/commerce/orders
    - silver/commerce/refunds
```

It runs when **each** of these tables was written again since its last run. A table is written when its task
succeeds: a task that fails, or that Airflow tries again, starts nothing. The other tasks of the pipeline that
writes it do not matter: it can still run, or fail later.

The pipeline that writes the table needs no change. The factory reads the name of the table,
`<layer>/<domain>/<table>`, from `target.path` in the job after `--job-json`, and declares it to Airflow as the
dataset `lake://<layer>/<domain>/<table>`. That name is the same in every environment. The page *Datasets* of Airflow
shows who writes and who waits.

Good to know:

- **A new pipeline is paused on the cluster**, like every other one. While it is paused, new tables do not start it.
  Turn it on; the next time that all its tables are written it runs.
- It has no next run, so the alert on overdue runs
  ([k8s/charts/observability](../k8s/charts/observability/README.md)) does not see that it does not start. Another one
  does: `PipelineBehindTables`, when all its tables were written some time ago and it has had no successful run since.
  When a table does not come, the alert is the one of the pipeline that writes it.
- Clearing a task that writes a table, by hand, writes the table again, and starts the ones that wait.
- A table of CDC cannot be waited for: it follows its database and is never finished. Use a cron line.
- A job that is a file inside the pod (`--job`) does not say which table it writes, so nothing can wait for that one.

[check-pipelines](#checking-a-pipeline) finds a table that no pipeline writes, and pipelines that wait for each other.

## Gold tables

A gold job ([GOLD_JOB_SPEC.md](../processors/GOLD_JOB_SPEC.md)) carries one SQL query. Keep the query
in its own file, `domains/<domain>/gold/<table>.sql`, where it can be read, linted and tested as SQL,
and let the template put it in the job. Paths in `include` start at `dags/`:

```yaml
  - task_id: gold_daily_sales
    operator: kubernetes_pod
    upstream: [silver_orders, silver_refunds]
    image: duckdb-gold:latest
    service_account_name: gold-runner
    arguments:
      - --job-json
      - >-
        {% set query %}{% include 'domains/commerce/gold/daily_sales.sql' %}{% endset %}
        {"version": 1, "query": {{ query | tojson }}, "keys": ["day", "currency"], ...}
```

The upstream tasks are those that write its inputs, and a test checks it. What a measure means is in
[docs/business-rules.md](../docs/business-rules.md), and changing that needs the owner. A real
example with three tables is in [commerce/lake_daily.yaml](dags/domains/commerce/lake_daily.yaml).

## Rejected rows

In `commerce__lake_daily`, a row that a quality rule rejects is left out of the silver table and
written to the quarantine with the reason:

| | |
|---|---|
| Silver table | `s3://<lake>/silver/commerce/<table>` |
| Rejected rows | `s3://<lake>/quarantine/commerce/<table>`, only for the tables whose job has a `quarantine` rule or section |
| Columns | those of the silver table, plus `_rejection_reason` (e.g. `range:grand_total`) |
| What is kept | the rows rejected by the last successful run: each run replaces them, like the table |

No files there means that the last successful run rejected nothing. A job that fails (a `fail`
rule, or more than `max_rejected_ratio` of the rows rejected) writes nothing, so silver and
quarantine stay as the previous run left them; what each rule found is in the
[quality results](#quality-results). On AWS, objects under `quarantine/` also expire after 30 days.

To look at them on kind, forward MinIO and take the keys from the cluster:

```bash
kubectl -n lake port-forward svc/minio 9000:9000 &
kubectl -n data-pipelines get secret lake-s3-credentials -o jsonpath='{.data.AWS_ACCESS_KEY_ID}' | base64 -d
kubectl -n data-pipelines get secret lake-s3-credentials -o jsonpath='{.data.AWS_SECRET_ACCESS_KEY}' | base64 -d
```

Then in any DuckDB shell:

```sql
CREATE SECRET lake (TYPE s3, KEY_ID '<access key>', SECRET '<secret key>',
                    ENDPOINT '127.0.0.1:9000', URL_STYLE 'path', USE_SSL false);
SELECT _rejection_reason, * FROM read_parquet('s3://lake/quarantine/commerce/orders/*.parquet');
```

On AWS, use your own credentials and the bucket of the Terraform output `lake_bucket`.

## Quality results

Every silver and gold job of `commerce__lake_daily` keeps what its rules found, also when a rule only warns
and when the job fails its gate. The files in `s3://<lake>/quality/silver` and `s3://<lake>/quality/gold` have the
same columns: a row for each rule (and in silver each cast-checked column) of each run, with the number of violations
and the row counts of the run. Columns: [Stored results](../processors/SILVER_JOB_SPEC.md#stored-results), and
[what is different in gold](../processors/GOLD_JOB_SPEC.md#stored-results): only `rows_out` is filled.

They are never replaced by a later run and do not expire. A retried or cleared task replaces only
its own result, because `run_id` is the id of the DAG run. A job that stops for another reason than its rules (no
database, no memory) has no result: look at the task in Airflow.

With the DuckDB secret of [Rejected rows](#rejected-rows):

```sql
CREATE VIEW quality AS
SELECT *, split_part(target, '/', -3) AS layer, split_part(target, '/', -1) AS table_name,
       coalesce(rows_in, rows_out) AS rows_checked   -- gold checks the rows it made
FROM read_parquet(['s3://lake/quality/silver/*.parquet', 's3://lake/quality/gold/*.parquet']);

-- When commerce__live_checks has run: add 's3://lake/quality/live/*.parquet' to the list. It counts no rows_checked.

-- What did the rules find in the last 7 days? Add AND action = 'warn' for the warnings alone.
SELECT started_at, layer, table_name, rule, action, violations, rows_checked, status
FROM quality
WHERE violations > 0 AND started_at > now() - INTERVAL 7 DAY
ORDER BY started_at DESC, table_name;

-- Which runs did a rule or a limit stop, and why?
SELECT DISTINCT started_at, layer, table_name, run_id, error
FROM quality WHERE status = 'failed' ORDER BY started_at DESC;

-- Is a table getting worse? Share of the rows that violate each rule: last 7 days against the 30 before.
SELECT layer, table_name, rule, action,
       avg(violations / rows_checked) FILTER (started_at > now() - INTERVAL 7 DAY) AS last_7_days,
       avg(violations / rows_checked) FILTER (started_at <= now() - INTERVAL 7 DAY) AS before
FROM quality
WHERE rows_checked > 0 AND started_at > now() - INTERVAL 37 DAY
GROUP BY ALL
HAVING last_7_days > coalesce(before, 0)
ORDER BY last_7_days - coalesce(before, 0) DESC;
```

The row counts belong to the run and repeat on each of its rows: do not add them up over rules.

## New columns

A job that reads a whole table takes a new source column along, and CDC adds one by itself. At the end of
`commerce__lake_daily` the task `check_columns` says which columns are in the lake although no
[definition](../analytics/README.md) describes them, and whether their names sound personal:

```text
WARNING silver.commerce.products: new column supplier_email (string) is not described, and its name sounds personal
```

It is a report: the task is green, nothing waits for it, and gold is built. It fails only when it could not check, for
example without access to the lake. The lines are in the log of the task, and the whole report in
`s3://<lake>/quality/columns/commerce/<DAG run>.json` ([format](../analytics/README.md#the-report)).
What to do about a finding, and how to let a new column stop the pipeline:
[analytics/README.md](../analytics/README.md#columns-that-nobody-described).

## Where a column or a row comes from

`commerce__lake_daily` can be followed from silver back to the source, by column and by row, with
the command line tool in [lineage/](../lineage/README.md). It reads the pipeline file, the lake and
the run records: each bronze and silver task keeps its job and its result line, which names the run
and its columns, in `s3://<lake>/_runs/<layer>/commerce/<table>/<DAG run>/<run id>.json`. `<DAG run>`
is Airflow's `ts_nodash`, in UTC.

With MinIO forwarded and its two keys at hand, as [above](#rejected-rows):

```bash
export AWS_ENDPOINT_URL_S3=http://127.0.0.1:9000 AWS_REGION=us-east-1
export AWS_ACCESS_KEY_ID='<access key>' AWS_SECRET_ACCESS_KEY='<secret key>'
export DUCKDB_SILVER_CMD="uv run --project ../processors/duckdb/silver duckdb-silver"
aws s3 cp --recursive s3://lake/_runs /tmp/runs

cd lineage
uv run stack-lineage row silver.commerce.orders order_id=42 --engine duckdb \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml --record /tmp/runs
```

```text
s3://lake/silver/commerce/orders
  not in silver: in the quarantine
    range:grand_total (quarantine)
    quarantine: s3://lake/quarantine/commerce/orders: row 0 of part-00000-ea04...parquet, processed at 2026-12-22T02:17:05.435728Z, run record /tmp/runs/silver/commerce/orders/20261221T021700/ea04...json
    bronze: s3://lake/bronze/commerce/orders: row 41 of part-00000-5c7c...parquet, ingested at 2026-12-22T02:17:04.895528Z, run record /tmp/runs/bronze/commerce/orders/20261221T021700/5c7c...json
    source: postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders  order_id = 42  (not read: it may have changed or gone since)
```

The tool runs the silver job again on a copy of the bronze rows, so it needs a silver engine on
your machine. `orders` is written by Spark; DuckDB is lighter, and the tool says `unknown` if its
answer does not match the table. Only the last run can be explained, because each run replaces the
tables. For a column, use `columns silver.commerce.orders currency` with the same options.

## Pipeline reference

### DAG level

Every key except `tasks` is passed to Airflow's `DAG(...)`, so any DAG argument works
(`schedule`, `max_active_runs`, `dagrun_timeout`, `params`, `doc_md`, ...). The factory
adds:

| Key | Default | Notes |
|-----|---------|-------|
| dag_id | `<domain>__<pipeline>` | from the folder and file names; not configurable, so it is unique |
| `schedule` | `null` (manual) | a cron line, or `{tables: [...]}` ([Waiting for tables](#waiting-for-tables)); Airflow alone would default to daily |
| `catchup` | `false` | Airflow alone would backfill since `start_date` |
| `start_date` | required | here, in `_defaults.yaml` or in `default_args`; a bare date is midnight UTC |
| `tags` | `domain:<domain>` | plus the domain's and the pipeline's tags |
| `doc_md` | "Generated from …" | shown in the DAG's details in the UI |
| `default_args` | `{}` | merged key by key: pipeline over domain |

Merge order: factory defaults → `_defaults.yaml` → pipeline file.

### Task level

| Key | Required | Meaning |
|-----|----------|---------|
| `task_id` | yes | unique in the DAG |
| `operator` | yes | an operator type from the table below |
| `upstream` | no | a task_id or a list: tasks that must finish first |
| `downstream` | no | a task_id or a list: tasks that wait for this one |
| anything else | | passed to the operator (`retries`, `pool`, `trigger_rule`, `image`, …) |

Use `upstream`, `downstream` or both: they are merged into one set of edges, and cycles
are rejected.

### Value formats

- **Durations** (`retry_delay`, `max_retry_delay`, `execution_timeout`, `sla`,
  `dagrun_timeout`): seconds (`90`) or `"30s"`, `"5m"`, `"1h30m"`, `"2d"`.
- **Dates** (`start_date`, `end_date`): `2025-01-01` or `2025-01-01T06:00:00`; UTC unless
  an offset is given.
- **Templates**: Jinja works in any templated field, e.g. `"{{ params.dataset_name }}"`,
  `"{{ ds }}"`. Values from the trigger's JSON override `params`. `{% include 'domains/...' %}` reads a
  file under `dags/` (the factory sets `template_searchpath`).

## Operator types

All operator logic lives in [`dag_factory/operator_factory.py`](dags/dag_factory/operator_factory.py).

| `operator` | Airflow operator | Use it for |
|------------|------------------|------------|
| `kubernetes_pod` | `KubernetesPodOperator` | **the default for compute**: any processor image |
| `docker` | `DockerOperator` | compute on a Docker daemon (workers need access to it) |
| `trigger_dag` | `TriggerDagRunOperator` | starting a pipeline of another domain |
| `bash` | `BashOperator` | light orchestration only (calling a service's CLI or API), never data processing |
| `empty` | `EmptyOperator` | joining or fanning out branches |

### `kubernetes_pod`

Any `KubernetesPodOperator` argument (`image`, `cmds`, `arguments`, `env_vars`,
`image_pull_policy`, `labels`, `node_selector`, `service_account_name`, …), plus these
shortcuts the factory converts into Kubernetes objects:

```yaml
resources:                      # → container_resources
  requests: {cpu: 250m, memory: 256Mi}
  limits: {cpu: "1", memory: 1Gi}
volumes:                        # → volumes + volume_mounts
  - {name: data, host_path: /tmp/airflow-data, mount_path: /app/data}   # host_path_type: DirectoryOrCreate
  - {name: jobs, pvc: jobs-claim, mount_path: /jobs, read_only: true}
  - {name: cdc, config_map: cdc-applier-jobs, mount_path: /jobs}       # read-only unless read_only: false
                                # any volume: sub_path; config_map: optional: true when it may be absent
secrets:                        # Kubernetes secrets
  - {secret: db-commerce-bronze-reader, key: password, env: SOURCE_DB_PASSWORD}   # one key → one env var
  - {secret: lake-s3-credentials}                                  # every key → env vars
  - {secret: certs, mount_path: /etc/certs}                         # mounted as files
env_from:                       # every key of a ConfigMap or Secret → env vars
  - {config_map: lake-config}
  - {secret: lake-s3-credentials, optional: true}   # optional: may be absent in an environment
                                # prefix: LAKE_ puts LAKE_ before each name
security_context: {}            # pod securityContext; default runAsNonRoot + seccomp RuntimeDefault
container_security_context: {}  # default allowPrivilegeEscalation: false, drop ALL; {} = none
```

The two security-context defaults make processor pods pass Pod Security `restricted`
(images run as a numeric non-root USER); they also apply when `default_args` does not set
them. Examples using all of this: [`dags/domains/commerce/`](dags/domains/commerce/).

**Images** are written without a registry (`duckdb-bronze:1.0`); the factory prepends
`$DAG_FACTORY_IMAGE_REGISTRY` (empty locally for kind, the ECR or GHCR registry in the
cloud). An image that already names a registry (contains `/`) is left as is.

`name` defaults to the task_id with dashes. **Which cluster** to use is not in the YAML:
it comes from the `kubernetes_default` connection (`AIRFLOW_CONN_KUBERNETES_DEFAULT` in
`docker-compose.yml`), so the same pipeline runs against kind locally and a cloud cluster
in production.

### `docker`

Any `DockerOperator` argument (`image`, `command`, `environment`, `docker_url`,
`network_mode`, `auto_remove`, …), plus:

```yaml
mounts:
  - {source: /srv/lake, target: /lake, type: bind, read_only: false}
```

The compose setup does not mount the Docker socket into the workers; add
`/var/run/docker.sock:/var/run/docker.sock` before using this type locally.

## Checking a pipeline

```bash
make -C airflow check-pipelines                                           # every pipeline
make -C airflow check-pipelines FILE=dags/domains/commerce/lake_daily.yaml
```

It takes a few seconds and needs no Docker, cluster, database or credentials (the first time, `uv` downloads
its libraries). Each mistake is one line that says the file, the task, the place and the nearest right name,
and the command then fails:

```
commerce/lake_daily.yaml, task bronze_products: target.mode "overwite" is not known. Use overwrite, append or error_if_exists.
```

`make -C airflow test-unit` runs it too, so CI does for every domain. For programs, from the root of the
repository: `uv run airflow/check_pipelines.py --json [FILE ...]`. The exit code is 0 without a mistake, 1 with
one, and 2 when the check cannot run.

| It checks | With |
|---|---|
| the structure of the file, and that no two files have one dag_id | the DAG factory (next section) |
| the job after `--job-json` | the code of the processor that will run it |
| that a pipeline writes each table of `schedule: {tables: [...]}`, that it is not a live one, and that no pipelines wait for each other | the jobs of all pipelines, also when `FILE` names one, and the values of the chart `cdc-applier` |
| that the image exists | [ci/components.toml](../ci/components.toml) |
| the namespace and the service account, and that the account fits the image | the values of the charts `pipeline-runtime` and `airflow` |
| that no password or key is written in the file | names such as `password` or `token`, connection strings, and keys known by their shape |

A processor stops at the first mistake of a job, so a job with two can show the second one on the next run.

### What it does not check

A line that starts with `not checked:` names a task that the command cannot judge:

- the jobs of `cdc-applier`, and a job that is a file inside the pod (`--job`);
- a task with a command of its own (`cmds`), such as `check_columns`;
- an image that is not built in this repository;
- a job whose template uses something that only Airflow knows, such as `macros`;
- `engine_options.rust`. The rest of a Rust job is checked with the rules of the DuckDB engine, not with the Rust
  code itself: both follow the same [job specs](../processors/BRONZE_JOB_SPEC.md).

It says nothing about these, because no single task shows them:

- whether a table, a column, a bucket, a Kubernetes Secret or an Airflow variable exists, or a password is right;
- what an engine finds only when it runs, such as a wrong function in a gold query, or a type that the source does
  not have;
- a misspelled Airflow argument (`retires`): Airflow refuses it when it builds the DAG, which CI tests;
- a password in a place or under a name that does not look like one.

## Validation and errors

Definitions are validated when they are loaded, with the file and the task in every
message: unknown operator types, duplicate task_ids, dependencies on unknown tasks,
self-dependencies, cycles, bad durations or dates, missing `start_date`, a pipeline that waits for its own
table. Unknown operator
arguments are rejected by Airflow itself when the DAG is built, so a typo such as
`bash_comand` fails at parse time, never at run time.

Because every DAG comes from one file, a broken YAML file is **logged and skipped**
rather than breaking all domains: the scheduler log shows
`Skipping pipeline <path>: <reason>` and that DAG does not appear. The tests (below) load
every pipeline strictly, so run them before merging.

Two files with one dag_id, such as `orders.yaml` and `orders.yml` in one domain, are an error:
**neither** is built, so that the pipeline never runs from the wrong file. The scheduler log shows
`Skipping pipelines: dag_id ...` with both paths, and the tests fail.

## Testing

```bash
make -C airflow test-unit          # check-pipelines, YAML validation (+ DAG building with the Airflow venv)
make -C airflow airflow-venv       # once: Airflow 2.11.0 / Python 3.12, as in the image
make -C airflow test-integration   # start the compose stack (test-compose), run test-waiting, parse the DAGs in apache/airflow:2.11.0
make -C airflow test-waiting       # a real scheduler: a pipeline starts when all its tables are written, never for a failed task
make -C airflow lint               # ruff + flake8 (docs/code-style.md) + compose syntax
```

What those run, from the repository root:

```bash
uv run airflow/check_pipelines.py                         # check-pipelines
uv run pytest tests/dag_factory tests/pipeline_check      # YAML validation; DAG-building tests skip without Airflow
```

To run all of them, use an environment with Airflow 2.11.0 (the image's version; its
Python is 3.12; the factory keeps 3.9 syntax, the oldest Python of the 2.11 images):

```bash
uv venv --python 3.12 .venv-airflow
VIRTUAL_ENV=.venv-airflow uv pip install "apache-airflow==2.11.0" \
  apache-airflow-providers-cncf-kubernetes apache-airflow-providers-docker pytest \
  -c https://raw.githubusercontent.com/apache/airflow/constraints-2.11.0/constraints-3.12.txt
AIRFLOW_HOME=$(mktemp -d) .venv-airflow/bin/python -m pytest tests/dag_factory
```

Or check against the real image:

```bash
docker run --rm -v "$PWD/airflow/dags:/opt/airflow/dags:ro" apache/airflow:2.11.0 \
  bash -c 'airflow db migrate >/dev/null && airflow dags list && airflow dags list-import-errors'
```

## Adding an operator type

1. Write a builder in `operator_factory.py` and register it. Import Airflow and providers
   **inside** the builder: the module must load without Airflow, and a DAG only imports
   what it uses.

   ```python
   @OperatorFactory.register("spark_submit")
   def _spark_submit(task_id, dag, **kwargs):
       from airflow.providers.apache.spark.operators.spark_submit import SparkSubmitOperator
       return SparkSubmitOperator(task_id=task_id, dag=dag, **kwargs)
   ```

2. Convert only what YAML cannot express (Kubernetes or Docker objects); pass everything
   else through, so Airflow keeps rejecting unknown arguments.
3. Add a test in `tests/dag_factory/test_builder.py` and update the expected list in
   `test_registry_lists_every_operator_type`, then document the type in the table above.

## Services

| Service | Port | Role |
|---------|------|------|
| airflow-init | | runs once: database migrations and the login |
| airflow-webserver | 8080 | UI and REST API |
| airflow-scheduler | | schedules DAG runs, parses `generate_dags.py` |
| airflow-worker | | Celery worker: starts the pods and containers, waits for them |
| airflow-triggerer | | deferrable operators |
| postgres | | Airflow metadata database |
| redis | | Celery broker |
| airflow-cli | | not started by `up` (profile `debug`): one command, `docker compose run --rm airflow-cli dags list` |
