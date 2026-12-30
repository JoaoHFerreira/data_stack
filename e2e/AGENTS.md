# AGENTS.md — e2e/

For AI coding agents. Human docs, with what is checked and why: [README.md](README.md).

## Layout

```
e2e/
├── Makefile                      # contract targets; test-integration = tools and deps of k8s/, then the script
├── values-airflow.yaml           # on top of k8s/charts/airflow/values-local.yaml
├── demo/demo.sh                  # the demo (docs/demo.md): `make demo*` in the root Makefile calls it
├── demo/sql/                     # what its steps show and change in the source databases
├── scripts/kind-e2e.sh           # the test: demo commands, the data check after each run, diagnostics
├── scripts/kind-lib.sh           # shared with cdc/: cluster, images, releases, source databases, port-forwards
├── scripts/pipeline-lib.sh       # install Airflow, start and follow a DAG run; for the demo and the test
├── src/pipeline_e2e/
│   ├── pipeline.py               # images of the pipeline: from its YAML and ci/components.toml
│   ├── datasets.py               # the tables, their keys, the rows silver keeps, the expected quality results
│   ├── gold_check.py             # the gold tables, calculated again from the source rows
│   ├── columns.py                # the columns of the silver and gold files against analytics/tables
│   ├── lake_check.py             # source databases and lake -> one result per dataset and layer, quality/<layer> and _runs
│   ├── trino_check.py            # the gold tables again, read with SQL; the clean ones, and that those with personal columns are not there
│   ├── metabase_check.py         # the totals on the dashboard, read through Metabase's API
│   ├── portal_check.py           # what the server of the data portal answers, one line per subject
│   ├── portal_rights.py          # what its keys and users must be refused; the key for Metabase
│   ├── requested.py              # requests for new tables to the portal, and the check of what Airflow made of them
│   ├── show.py                   # gold, quality results and quarantine as tables in the terminal
│   └── cli.py                    # pipeline-e2e images | check-lake | check-trino | check-metabase | check-portal | check-requests | request-tables | request-gold | metabase-key | show-gold | show-quality | show-quarantine
├── cdc/                          # a component of its own: the CDC test (cdc/AGENTS.md)
├── observability/                # a component of its own: the alerts test (observability/AGENTS.md)
└── tests/unit/                   # the comparison; that it matches the pipeline; the scripts, with stand-ins (stubs/)
```

## Commands

```bash
make -C e2e lint              # ruff, flake8, mypy, shellcheck
make -C e2e test-unit         # no cluster
make -C e2e test-integration  # kind; not possible in the sandbox, where kind does not start
```

## Invariants — do not break

1. The DAG and the charts run as they are. Only sizes, the seed scale and the workload switch may
   differ, in the script or in `values-airflow.yaml`. A security default is never relaxed here.
2. The data check compares keys with the source. Do not replace it with a row count or `> 0`.
3. No retries: a task in `up_for_retry` fails the test. Only the demo allows them (`ALLOW_RETRIES=1`).
4. Every component whose image or configuration the pipeline uses is in `depends_on` of `e2e` in
   `ci/components.toml` (a unit test checks it).
5. Passwords are read from the cluster's Secrets, never written in the script.
6. `gold_check.py` never runs or imports the SQL of a gold table: it is a second opinion, written from
   [docs/business-rules.md](../docs/business-rules.md).
7. The demo installs nothing in its own way: it uses the functions and scripts of the tests, and the tests run
   its steps. A new step of the demo goes into `kind-e2e.sh` or `../e2e/cdc/scripts/kind-cdc-e2e.sh` too.
8. The demo uses only its own kubeconfig, and `down` deletes only what `start` noted in `DEMO_HOME`.

## How to

- **A gold table is added or a measure changes**: the unit tests fail when a table, its keys or its
  inputs differ from the job; add the calculation to `GOLD_TABLES` ([the recipe](../docs/recipes/add-a-gold-table.md)).

- **The pipeline gets a table**: [the recipe](../docs/recipes/add-a-table.md).
- **The pipeline changes a `drop` or `quarantine` rule**: the unit tests fail; update `DATASETS`
  ([the recipe](../docs/recipes/add-a-quality-rule.md)).
  A `filters` entry or a `where` in a silver job also needs a new `kept_in_silver` condition.
- **A silver job deduplicates by something else than the primary key**: put its keys in `same_when_equal`.
  The check expects the row with the lowest key, so the job needs `order_by` the key and `keep: earliest`.
- **The portal gets a connection or a chart gives it a right**: add its kind to `CONNECTED`, its settings to `use_portal` in
  `kind-e2e.sh`, a check of what it shows, and an attempt in `portal_rights.py` that must be refused.
- **The pipeline uses another image**: nothing in the script; add its component to `depends_on`.
- **A script calls `kubectl`, `helm`, `docker` or `kind` in another way**: the unit tests put the programs of
  `tests/unit/stubs/` first on the path. Each looks for a piece of the text of the command (or of its SQL) and keeps
  what it "did" in the folder `$STATE`, where a test puts the case that it wants, such as a failed release. A command
  or query that changed needs its line there too.
- **Wait shorter or longer**: `TRY_EVERY` (seconds between two tries), `FORWARD_TIMEOUT` (one try to open a port) and
  `POLL_SECONDS` (between two looks at a DAG run) have their defaults where the scripts read them; the unit tests
  lower them.

- **The portal asks more in a request, or writes other files**: `requested.py` sends what the pages send. Its three tables must
  not be read by a pipeline of this repository: if `commerce__lake_daily` gets one, a unit test fails; choose another.

## Decisions and gotchas

- The cluster of `kind-e2e.sh` mounts a copy of the repository (`CLUSTER_FILES`), with one commit on `main`. The portal makes its
  branches there and the script merges them. The images and charts still come from this repository. The demo and the
  other two tests mount the repository itself.
- The requested tables run before `check_sql`: in CI that step deletes the images of the processors.
- Their combined table is switched on before the tables that it waits for: Airflow keeps no writes for a paused pipeline. The
  others run one at a time, because the node has no CPU for more pods.
- The combined table leaves out purchase orders without a date (drafts), as the portal does; the seed has some.
- A change to `scripts/kind-lib.sh` runs all three end-to-end tests, and `values-airflow.yaml` also serves
  `observability/`; what only one of them needs stays in its script.
- Separate from `k8s/scripts/kind-smoke.sh`: the smoke test needs one image and a few minutes, and
  runs for every chart change. This one builds the processor images and runs a DAG.
- The first run is not triggered: the DAG is unpaused, which starts the latest daily run at once. `dags trigger`
  would add a second run, which rewrites the lake while it is being compared. Later runs are triggered.
- `break_row.sql` keeps the CHECK constraint of `sales.orders` true, so PostgreSQL accepts the row. It refuses to
  break more than 1% of the orders: above `max_rejected_ratio` the silver job fails instead of using the quarantine.
- A `helm install` that was killed leaves the release in `pending-install`, and Helm then refuses to touch it.
  `release` in `kind-lib.sh` removes such a release first.
- `kubectl port-forward` once hung in CI without a word, with its pod ready and the cluster idle; the cause is not
  known. `open_forward` in `kind-lib.sh` replaces a try that does not open and writes what kubectl did to the log.
  If "did not open" is in a log, read those lines: they say at which request it stood still.
- The unit tests run the scripts of the cluster tests with stubs that listen on the ports the script forwards to, so a
  fixed port fails them when another program holds it. `kind-cdc-e2e.sh` therefore takes `CDC_*_PORT` (defaults `25432`,
  `23306`, `29000`), and `test_demo.py` gives each a free port, as it does for `PORTAL_PORT`. `kind-e2e.sh` still has
  fixed ports (`15432`, `13306`).
- `metabase-key` can run again on the same Metabase: it uses the group `Data portal` that is there, and gives it no right
  beyond the view of *From Git* (another right, or a key of that name for another group, stops it). The key of that name
  is regenerated, which makes the old key stop working at once; the new one is printed.
- Ctrl-C reaches the subshells of `demo.sh ui` before the script can stop them, so they trap INT themselves.
- With fewer than 6 CPUs, `start full` runs one task of the DAG at a time: next to Kafka a second pod may not get its CPU.
- Task states come from the metadata database with SQL. The Airflow CLI would start a second
  interpreter inside the scheduler's memory limit at every poll.
- Images are always built, never reused because the tag exists: a `:dev` image from another day
  tests other code. Locally Docker's layer cache makes this cheap. In CI the build reads the cache
  that each component's `image` job writes (`scope=<component>`), and never writes it.
- Disk is the tightest resource in CI. The `docker` toolchain removes preinstalled SDKs when less
  than 50 GB are free, and the script deletes each image and the build cache after loading it, only on GitHub Actions.
- Trino and Metabase are installed after the run, so that they share neither memory nor disk with the pipeline: on GitHub Actions the
  processor images are removed from the node first. A test of its own would have to build those images and run the
  pipeline again, only to have gold files to read.
- The data portal comes last, because it reads all the others. Its server gets no `AWS_*` key: `use_lake` exports the one of
  the pipeline, and with it a missing right of `lake-reader` would not show.
- `check-portal` needs a run that rejected a row, and compares its counts: that tells the last run from the one before.
- `check-portal` fails when lineage says "if it is text". Right after a run the lake proves the type of every column, for the
  files of all three engines; without the statistics of `_ingested_at` it does not (`portal/server/.../connections/lineage.py`).
- `check-portal` needs no cluster, only the variables of `use_portal` and `with_sources`. Where kind does not start, try a
  change against containers: MinIO with the chart's policy file, the databases of `oltp_simulator/docker`, the DuckDB
  processors for every job, and Trino, Metabase and Airflow as in `portal/server/integration`. Then give it a wrong right and see
  its line fail.
- Changes of `portal/server/.../connections/` and `connectors/` run this test; the pages and the rest of the server do not (`ci/components.toml`).
- Two tasks at a time: the whole DAG asks for more CPU than a 4 CPU node has left.
- The processor pods are deleted by Airflow when they finish; their logs are in the task pods, kept
  by `delete_worker_pods: "False"`.
