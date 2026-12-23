# Status and open points

Read [Open points](#open-points) for what is left and [Components](#components) for what each
part does and what it lacks. Below them is the build history, kept as a record: **do not take
numbers or "next" steps from it**.

Legend: ✅ done · 🟡 in progress · ⬜ not started · ⏸ parked

## Open points

| ID | What | Needs | Status |
|---|---|---|---|
| O1 | First AWS deployment (dev, then prod) | the owner: AWS account IDs, repository variables and environments ([ci/README.md](../ci/README.md#github-settings-to-configure)); prod also a self-hosted runner. First apply with `enable_platform=false`, then MySQL binlog retention and `CREATE DATABASE metabase` by hand | ⏸ |
| O5 | Kafka on MSK with IAM login | support in the Connect image and the applier; until then SCRAM or TLS | ⏸ if MSK is used |
| O6 | No query engine on AWS, and no dashboard on gold there | O1; then steps 4 to 6 of [query-engine.md](detailed-todo/query-engine.md#steps). Taking the source databases away from Metabase also waits for question 9 | ⏸ done on a laptop: Trino, and one dashboard in Metabase |
| O7 | Remove the Trivy exception for CVE-2026-75595 | pyspark with netty ≥ 4.2.17; the exception expires on 2027-03-31 | ⬜ blocked |
| O9 | `main` is not protected | the owner: apply the rulesets, which are ready for one maintainer | 🟡 |
| O15 | No license | the owner's choice: Apache 2.0 or MIT | ⬜ |
| O17 | Data quality: CDC tables have no checks, source and lake are not compared, shared rules are repeated | the owner: the decisions in [data-quality.md](detailed-todo/data-quality.md#what-the-owner-decides) | 🟡 batch silver done |
| O18 | The demo of the whole platform was never run on a laptop, so its memory is not measured | `make demo` and `make demo-full` on a laptop ([demo.md](demo.md)) | 🟡 runs in CI |
| O20 | Alerts reach nobody, and nobody notices when the cluster is gone | the owner: where alerts go; then an outside check | 🟡 proven on kind |
| O23 | Personal data is not masked, and stays in CDC tables after a customer is deleted | the owner: which columns stay, and whether a delete erases them | ⬜ |
| O24 | CDC misses rows that MySQL deletes through `ON DELETE CASCADE` | the owner: fix or accept | ⬜ documented |
| O28 | Pipelines on AWS ask for image tag `dev`, which CD never publishes; a deploy only warns when an image is missing | update the branch `claude/gap-o28-pipeline-image-tag`, which conflicts with `main` now, and merge it; then prove it on AWS | ⏸ |
| O29 | Airflow on AWS finds no pipelines: git-sync names an example repository and follows `main` | the repository and the deployed commit set by Terraform | ⏸ |
| O30 | The data portal proposes tables only on one computer, as a branch: GitHub is not connected, and "Combine tables" shows no real rows | GitHub: step 5 of [connectors.md](detailed-todo/connectors.md#steps), with a token of the owner. The rows: clean tables without personal columns in Trino ([decided](#decisions)), not started. Order of the rest: [portal-connections.md](detailed-todo/portal-connections.md) | 🟡 steps 1 to 9 done, 8 for gold only; 11 and 12 as local branches |
| O38 | Every night reads every table in full | a talk with the owner, then a design | ⬜ |
| O39 | No safe way to load a past day again | O38 | ⬜ |
| O40 | No `SECURITY.md`; private reporting and Dependabot security updates are off | the owner: two settings | ⬜ |
| O42 | The portal shows no rows of live (CDC) and raw tables | definitions that mark personal columns; for the eight live tables the owner says who writes them (question 22) | 🟡 check results of gold are done |
| O45 | The portal has no rights on AWS: no role that reads the lake, and Terraform does not create the Secrets `db-*-catalog-reader` | O1, and a chart for the portal | ⏸ |
| O46 | The `rust-silver` image is often built from nothing in CI, about 12 minutes: the caches of all pull requests did not fit in the limit | look at later runs: do the build steps say `CACHED`? | 🟡 only `main` writes the caches now; the first pull requests since then were `CACHED`, in about 2 minutes |
| O55 | On AWS the Jobs that create the database users miss two passwords in `sources` | the namespace in `k8s_secrets`, with a test | ⏸ |
| O56 | On AWS Airflow and Metabase keep the old password when RDS replaces it | users of their own, or a copy that follows | ⏸ |
| O57 | On AWS the spot machines are never used: no pod may run there, and nothing starts them | an autoscaler and the setting in the pods, or no such group | ⏸ |
| O60 | Two small faults in the end-to-end tools: `make -C e2e test-unit` fails when another program uses port 23306, 25432 or 29000, and `pipeline-e2e metabase-key` works only once per Metabase | free ports in `kind-cdc-e2e.sh`; use the group that is there | 🔴 CI is not affected |
| O62 | Nobody hears that a gold table which waits for other tables is not made any more: it has no time, so the alert on overdue runs cannot see it, and a pipeline that is still paused looks the same | an alert on the age of the table | ⬜ |

Evidence, fixes, complexity, model and order: [GAPS.md](GAPS.md). Closed numbers are not used again; the next free one is O63.

## Waiting for the owner

Every open question, with a recommendation and a place for the answer: [QUESTIONS.md](QUESTIONS.md).

## Decisions

| Date | Decision |
|---|---|
| 2026-12-21 | Reliability of every data pillar comes before the agent layer; each roadmap chapter is discussed before it starts |
| 2026-12-21 | One pull request per open point, with What, Why and Reference docs, and the change recorded in AGENTS.md |
| 2026-12-21 | Local and CI lake: Pigsty's community build of MinIO, because MinIO no longer publishes free images |
| 2026-12-21 | Code style: object oriented, semantic names, comments only for decisions ([code-style.md](code-style.md)) |
| 2026-12-22 | The Kaggle downloader is not part of the platform any more: CLI, pipeline and image removed (this closed O11) |
| 2026-12-22 | The end-to-end test runs on every pull request that affects it, not only on `main` and at night |
| 2026-12-22 | There is one maintainer, so `main` needs a pull request and green checks, not an approval |
| 2026-12-22 | Gold: a cancelled order is not a sale; a refund counts on the day of the refund; days are UTC ([business-rules.md](business-rules.md)) |
| 2026-12-22 | When a gap is finished, the next open one starts without asking ([rule](../AGENTS.md#rules)). Paused on 2026-12-23 |
| 2026-12-22 | Only work that can run locally: nothing that needs AWS is started (O1, O5, O28, O29, the AWS half of O6) |
| 2026-12-22 | The data portal is connected to one tool at a time, from the easiest to the most difficult ([list](detailed-todo/portal-connections.md)) |
| 2026-12-22 | [GAPS.md](GAPS.md) names a model for each gap, so that every session starts with the right one |
| 2026-12-23 | Finish what is open and start nothing new. Everything that needs the owner waits in [QUESTIONS.md](QUESTIONS.md), to be answered together later |
| 2026-12-23 | For that day's parallel work the owner allowed five agents at a time, one pull request for each, merged by the coordinating session when green. It is not a standing permission: a new session asks |
| 2026-12-23 | Self-service is the focus. The portal connects to kinds of tools (an orchestrator, an OLTP database, a dataviz tool), and one connector per tool handles what is special about it ([design](detailed-todo/connectors.md)) |
| 2026-12-23 | The connectors come before new features of the portal. Until GitHub is connected, the portal may write a branch in the local copy: only new files, never on `main`, nothing pushed. The second query engine is DuckDB, because it can be tried without AWS ([answers](detailed-todo/connectors.md#what-the-owner-decided)) |
| 2026-12-23 | People may ask a clean table with SQL and in the portal only when it has no personal columns. A table with one stays closed as a whole ([why](detailed-todo/query-engine.md#what-the-owner-decides)) |
| 2026-12-23 | The portal opens its pull requests on GitHub with the owner's own account ([what follows](detailed-todo/connectors.md#what-the-owner-decided)) |

Accepted limits, not planned: Rust silver holds the data in memory; Spark copies each file
once more on S3; Spark images are about 2.6 GB; CDC messages are JSON only; one applier per
table.

## How this file is kept

A pull request updates the row it changes, here and in the component's `AGENTS.md`. The pull
requests are the log; there is no log to append to. Long work is also saved by
`scripts/checkpoint.sh` (`list`, `restore`), and `scripts/dev-services.sh up` restores the test
services after a restart.

## Components

| Component | Folder | Status | What it does | Limits |
|---|---|---|---|---|
| Airflow DAG factory | `airflow/` | ✅ | One DAG file builds every DAG from YAML; operator factory; pipelines for `commerce`; Airflow 2.11.0. Two files with one name are an error. `make check-pipelines` in `airflow/` names each mistake in a pipeline and its jobs before a container starts, also in CI. Each night it also reports columns that nobody described. Compose stack: starts from a clean database; it writes nothing in the checkout or the home folder, and takes the cluster settings from `AIRFLOW_KUBECONFIG`; checked by `make test-compose` in `airflow/` | not tried with Docker Desktop on a Mac, nor with a real cluster |
| OLTP simulator | `oltp_simulator/` | ✅ | PostgreSQL `commerce` and MySQL `operations`, 9 tables each; repeatable seed with pinned digests; 16 workload scenarios | writes to the two databases are not one transaction |
| Bronze DuckDB | `processors/duckdb/bronze/` | ✅ | Full bronze spec; the default for small and medium tables | image about 725 MB |
| Bronze Spark | `processors/spark/bronze/` | ✅ | Full bronze spec; parallel JDBC reads for large tables | image about 2.6 GB; one extra copy per file on S3 |
| Bronze Rust | `processors/rust/bronze/` | ✅ | Full bronze spec; streams with little memory; 66 MB image | files on S3 up to 4 GiB; TLS only through `engine_options.rust.tls` |
| Silver spec, DuckDB | `processors/duckdb/silver/` | ✅ | [Silver spec](../processors/SILVER_JOB_SPEC.md) and its reference engine | — |
| Silver Spark | `processors/spark/silver/` | ✅ | Same results as DuckDB; for data that must spill to disk | image about 2.6 GB; one extra copy per file on S3 |
| Silver Rust | `processors/rust/silver/` | ✅ | Same results as DuckDB; 178 MB image; the finished image is tested on data, local and in S3 | holds the data in memory; `merge` rewrites the table; no private CA for MinIO |
| DuckDB gold | `processors/duckdb/gold/` | ✅ | Builds the gold tables of `commerce` from silver, and keeps what each rule found in `quality/gold` | DuckDB only; the result must fit in memory; reads Parquet, not Delta |
| Silver conformance | `processors/silver_conformance/` | ✅ | Runs the same jobs on the three engines against golden files; no known differences | CI builds the three engines and fails when one is missing or differs; local disk only, no S3 case |
| CDC | `cdc/` | ✅ | Debezium 3.8 on Kafka 4.4, applier into Delta, about 0.5 s end to end. It never writes an older value over a newer one, also after a restore, keeps every digit of a decimal, and merges the small files of its change log | no MSK IAM login (O5); JSON only; one applier per table; MySQL cascaded deletes are not captured (O24); nothing checks the tables (O17). Tables that an older version left wrong are not repaired by themselves ([how](../cdc/README.md#rows-that-an-older-version-left-wrong)). The offsets are committed to Kafka once per batch, without a second try; a restart recovers |
| Kubernetes charts | `k8s/` | ✅ | 10 Helm charts and a shared library; smoke test on kind in CI; Trino, the dashboards on gold and the monitoring are optional | the smoke test covers runtime, MinIO and databases, with seed and workload; Airflow, Trino and Metabase are covered by `e2e/`, Kafka by `e2e/cdc/`, the monitoring by `e2e/observability/`. Newer images: Dependabot, and a weekly workflow for those with a date as tag. On kind the API of Airflow takes the password of every user (question 17); off on AWS |
| End-to-end test | `e2e/` | ✅ | Airflow runs `commerce__lake_daily` on kind; bronze, silver and gold are compared with the sources, gold also in SQL through Trino and in the dashboard of Metabase, and what the server of the data portal answers. Four tables that are asked for in the portal are merged, made by Airflow and compared too. What the portal's keys must not do is tried too. It uses the commands of the [demo](demo.md) | bronze and silver by primary key, gold by value; `commerce__lake_daily` and four pipelines that the portal wrote, no CDC, no AWS |
| Data portal | `portal/` | 🟡 | shows the real tables: meaning, owner, schedule, rules and SQL from the files; rows, size, freshness and check results of clean and ready-to-use tables from the lake; alerts from Prometheus; the last run from Airflow; numbers of gold through Trino or DuckDB, with the rows behind them; links to the dashboards in Metabase; the way back of a column; the tables of the source databases. The search knows everyday words, and a table that nothing checks says so. "Bring data in" and "Combine tables" make the files of a real pipeline and put them on a branch of the local copy (`PORTAL_GIT`) | the pages are not opened in the cluster, only the server is asked; no clean tables in Trino (O30); no rows of live and raw tables (O42); no sign-in, so it listens on this computer only; no image or chart |
| Lineage | `lineage/` | ✅ | command line tool: where a column or a row comes from (batch, CDC, gold, dashboards), and which tables and cards use a column; it says which columns a cleaning step changed when the lake proves their type; the answers about cards are compared with a real Trino in CI; `--json` gives an answer as data, and a name that is nearly right gets a suggestion; also used by the portal | questions that somebody made in Metabase itself are not seen; no single row through the sums of gold; the portal shows columns, not rows |
| Table definitions | `analytics/` | ✅ | one file per batch silver and gold table: meaning, columns, owner, personal data. `make check-tables` in `analytics/` names each mistake in them, also in CI. Three jobs: register gold in Trino, publish the dashboard to Metabase, report columns that nobody described | live and raw tables have none (O42), so a new column there is only reported when its name sounds personal |
| Terraform | `terraform/` | ✅ | 15 modules; environments bootstrap, local, aws-dev, aws-prod; local environment applied on kind in CI | never applied on AWS (O1) |
| CI/CD | `.github/`, `ci/` | 🟡 | Pull requests: only affected components; the images just built are tested. `main`: build, scan, test, publish, sign, deploy. A part that is skipped without a reason is red. Also checks `scripts/` | deployments not configured (O1); a build that may still start from nothing (O46) |
| End-to-end CDC test | `e2e/cdc/` | ✅ | Both simulator databases → Debezium → Kafka → applier → Delta silver on kind: first copy, changes and a reload, compared by value | one broker, no AWS |
| Alerts test | `e2e/observability/` | ✅ | Breaks a pipeline, an applier and a connector on kind, and waits until their alerts arrive and end | the other alerts are only tested without a cluster; no receiver (O20); no AWS |

# Build history

The tasks that built the stack, 2026-12-20 to 2026-12-21, all finished.

## Task 14: review gaps

| ID | Item | Folders | Status |
|---|---|---|---|
| 14.1 | Repo hygiene: untrack `__pycache__`/`.pyc`; root `pytest` must not fail at collection without `~/.config/kaggle/kaggle.json` | root, src, tests | ✅ pyc untracked; tests/conftest.py dummy creds; testpaths=[tests]; 70 passed |
| 14.2 | Rust bronze Dockerfile: empty `CARGO_BUILD_JOBS` build arg breaks cargo (fixed in silver as `BUILD_JOBS`) | processors/rust/bronze | ✅ renamed to BUILD_JOBS; image + smoke OK |
| 14.3 | Processors fall back to `AWS_ENDPOINT_URL_S3` / `AWS_REGION` / `AWS_ALLOW_HTTP` when the job has no `s3` block (DuckDB + Spark, bronze + silver); spec text | processors | ✅ |
| 14.4 | Spark silver: read ns timestamps (→ us UTC) and keep unsigned int types; remove the strict xfails | processors/spark/silver, silver_conformance | ✅ ns timestamps → us (rounded like DuckDB), unsigned types restored with pyarrow after write; 92 unit + 75 integration + test-image 2 pass |
| 14.5 | Spec + contract: subnormal-double hash rule (adopt 15/16/17 round-trip, fix Spark), "all output columns nullable", conformance no longer "planned"; RUNTIME_CONTRACT bucket hash suffix, `quarantine` prefix + `LAKE_QUARANTINE_URI` in lake-config chart | processors/*SPEC.md, k8s | ✅ spec: 15/16/17 round-trip hash text (Spark fixed), all columns nullable, uint kept, conformance not "planned"; contract: LAKE_QUARANTINE_URI, bucket suffix; conformance 111 unit + 90 integration on 3 engines, no xfails |
| 14.6 | CDC: connector DB user `cdc_debezium` vs simulator `debezium`; Airflow pod-launch RBAC in namespace `cdc` for the CDC DAGs | cdc, oltp_simulator, k8s | ✅ cdc uses the simulator user `debezium`; `rbac.namespaces` [data-pipelines, cdc]; k8s lint + 69 tests, cdc lint + 80 tests |
| 14.7 | Airflow 2.7.3 → 2.11.0 (compose, Makefile, CI job, py version) to match the official chart | airflow, ci | ✅ 2.11.0 / Python 3.12 (ruff target py39), cncf.kubernetes 10.5.0; 62 tests on 2.11 venv; 4 DAGs parse in apache/airflow:2.11.0 with 0 import errors; old tracked airflow/logs untracked |
| 14.8 | CI/Terraform: ecr-push role trusts `*/v*` release tags; per-image `image_tags` map; `data_stack_image_tag` Variable set by the airflow chart | terraform, ci, k8s | ✅ push_refs + `refs/tags/*/v*`; `image_tags` map (platform, aws_stack, envs) + `IMAGE_TAGS_JSON` in ci; airflow chart sets `runtime.imageTag` and `LAKE_QUARANTINE_URI` Variables; terraform lint + tests, k8s lint + 69, ci lint + 120 pass |
| 14.9 | Final: full test run of every component, folder tree, summary | all | ✅ 2026-12-21: `make lint test-unit` ok for all 13 components; integration: airflow 0 import errors (2.11.0), oltp 13, duckdb bronze 26 / silver 6, rust bronze 6 suites / silver 3, spark bronze 18 / silver 75, cdc 19 (+1 skip), ci 1, conformance 90 on 3 engines |

Accepted / documented, not fixed here: kind smoke + Terraform local apply need a normal Docker host (run in CI); MSK IAM auth; Rust silver in-memory only; Spark S3 extra copy; JSON-only CDC; prod self-hosted runner.

## Task 15: code sanitization (docs/code-style.md)

Baseline 2026-12-21 (ruff C90,N,SIM,PLR,ERA,RET,BLE,B + flake8 CCR001/ECE001): findings per component below. Each item: adopt the shared lint config, fix every finding, OOP + semantic names, decision-only comments, ≤2 nesting levels; all make targets still green.

| ID | Component | ruff | flake8 | Status |
|---|---|---|---|---|
| 15.0 | Shared standard `docs/code-style.md` | | | ✅ |
| 15.1 | Kaggle CLI (`src/`, `main.py`) + airflow factory | 7 | 2 | ✅ CLI 133 → 0 (+5 unformatted), factory 47 ruff + 2 flake8 → 0; root `.flake8` + `[tool.ruff.lint]`, `make lint-root` (in `make lint`), flake8 in `make -C airflow lint`; MainMenu/DatasetManagementMenu, `_PodArgumentsBuilder`, `_parse_tasks` split; TRY003 + per-file PLC0415 ignored with reasons; built DAG args diffed identical; root 70 + factory 62 (Airflow venv) + integration (5 DAGs, no import errors) pass. Note: `build_all` now logs skipped files with `log.exception` (traceback) |
| 15.2 | processors/duckdb/bronze | 3 | 2 | ✅ 21 → 0; BronzeRun, ParquetWriter, BronzeCommand, _S3SettingsResolver; 160 unit + 26 integration pass |
| 15.3 | processors/spark/bronze | 7 | 2 | ✅ 74 → 0; _S3SpecResolver, split range_predicates, _roll_back; 170 unit + 18 integration pass |
| 15.4 | processors/duckdb/silver | 23 | 18 | ✅ 284 findings under the full config → 0; ruff + flake8 in `make lint`; classes TransformParser, RuleParser, PlanBuilder, StageQuery, SilverCommand…; errors renamed `InvalidJobError`/`QualityGateError`; 114 unit + 6 integration + conformance (duckdb) pass |
| 15.5 | processors/spark/silver | 22 | 26 | ✅ 185 → 0; shared modules identical to duckdb (diff empty); SilverCommand, StageQuery, S3ABucketSettings, UnsignedRestorer; generated SQL byte-identical (136 outputs); 92 unit + 75 integration + test-image 2 + conformance 90/90 on 3 engines |
| 15.6 | processors/silver_conformance | 5 | 8 | ✅ 44 → 0; DatasetReader, ConformanceReport, type table in canon; golden sha256 and probe output byte-identical; 111 unit + 90 integration (3 engines) pass |
| 15.7 | oltp_simulator | 36 | 19 | ✅ 225 findings → 0; seed split into ledger/orders/dataset with identical output (dataset hash checked); CommandRunner, ProgressReporter; 68 unit + 13 integration + image smoke pass; per-table digests of the seed pinned by a unit test |
| 15.8 | cdc/applier | 24 | 12 | ✅ 279 findings → 0; ruff + flake8 in `make lint`; MergeSourceBuilder, MergePlanner, PartitionPositions, KafkaRecord, ApplierCommand, InstanceRenderer; `InvalidJobError`; 80 unit + 19 integration (+1 skip) pass; cdc-connect rebuild only verifiable in CI (Alpine CDN blocked here) |
| 15.9 | ci/scripts | 9 | 6 | ✅ 65 ruff + 6 flake8 (+7 unformatted) → 0; ci/pyproject full rule set (line 110), `ci/.flake8`, flake8 in `make -C ci lint`; `_RegistryParser`, token-based `glob_to_regex`, `ChangeDetector`, `DiffUnavailableError`, release_info helpers; outputs/exit codes diffed against HEAD; lint + 120 unit + 1 Docker integration pass |
| 15.10 | Rust bronze + silver (clippy pedantic, naming, comments) | | | ✅ clippy pedantic 218 → 0 (bronze), 214 → 0 (silver); functions ≤ 60 lines (clippy.toml); 4 crate-wide allows with reasons; bronze 71 unit + 6 integration, silver 62 unit + 3 integration + conformance 30 (rust) pass |
| 15.11 | Final full test run | | | ✅ 2026-12-21: `make lint test-unit` ok for all 13 components; integration: airflow 0 import errors, oltp 13, duckdb bronze 26 / silver 6, rust bronze 6 / silver 3, spark bronze 18 / silver 75, cdc 19 (+1 skip; cdc-connect image reused, Alpine CDN blocked here), ci 1, conformance 90 on 3 engines |

## CI items, all resolved

| ID | CI check (PR #1) | Cause | Fix to make | Blocked on |
|---|---|---|---|---|
| T1 | `k8s / test-integration` | Docker Hub no longer serves `minio/minio`; `quay.io/minio/minio` answers `unauthorized` (MinIO stopped free images) | chart and `kind-smoke.sh` use Pigsty's community build `pgsty/minio` + `pgsty/mc` (owner approved 2026-12-21) | ✅ `k8s / test-integration` green on PR #13 |
| T2 | `terraform / test-integration` | same MinIO image (the local env installs the `minio` chart; the helm release hangs on the image pull until the job is cancelled) | same as T1 | ✅ `terraform / test-integration` green on PR #13 |
| T3 | `cdc / image` (cdc-connect) | not yet confirmed green after `apk upgrade` (brotli CVE); Alpine CDN is blocked in the dev sandbox | ✅ green on run 50822892934 (cb6991f) | — |
| T4 | `spark-bronze / image`, `spark-silver / image` | netty 4.2.7 inside pyspark's own jars (CVE-2026-75595) | ✅ green on run 50826113696 (671a9c4) with the dated exception (exp 2027-03-31); remove when pyspark ships netty ≥ 4.2.17 | — |

## Log

- 2026-12-21: task 15 (code sanitization) finished: every component at 0 ruff/flake8/clippy-pedantic findings, final full run green. Open: CI TODO T1/T2 (MinIO image).
- 2026-12-21: task 14 finished: all review items fixed, final full run green. Not runnable in this sandbox: kind smoke (k8s), Terraform local apply, AWS deploy — run in CI.
- 2026-12-21: 14.4 + 14.5 done (Spark silver ns/uint/subnormal hash; spec updated; conformance green on all engines, no xfails). Next: 14.9 final run.
- 2026-12-21: 14.3 (S3 env fallback) verified (unit 90/170/114/160; agent ran integration); 14.7 (Airflow 2.11.0) done.
- 2026-12-21: task 8 (silver conformance) finished and verified; task 13 (integration) finished and verified (airflow 62 tests, ci 120). Task 14 (review + fixes) next.
- 2026-12-21: task 13 (integration) finished: root README/AGENTS/CLAUDE/Makefile, commerce example DAGs, factory security-context defaults + config_map volumes; airflow + ci tests pass. Task 14 (review) next, next to task 8.
- 2026-12-21: task 12 (CI/CD) finished and verified locally; task 13 (integration) next, next to task 8.
- 2026-12-21: task 11 (Terraform) finished and verified (lint + 66 unit); task 12 (CI/CD) next, next to task 8.
- 2026-12-21: task 7 (Rust silver) finished and verified; task 8 (silver conformance) next, next to task 11.
- 2026-12-20: task 10 (k8s) finished: lint + 69 unit verified; kind smoke blocked by sandbox. Freed 16 GB of unused build cache (disk was full). Task 11 (Terraform) next, next to task 7.
- 2026-12-20: task 9 (CDC) finished and verified (second integration run green); next: task 10 (k8s) next to task 7.
- 2026-12-20: task 6 (Spark silver) finished and verified (same results as DuckDB on orders fixture, `_record_hash` included); task 7 (Silver Rust) next, next to task 9.
- 2026-12-20: task 3 (Spark bronze) finished and verified; task 6 (Spark silver) started next to task 9.
- 2026-12-20: task 5 (silver spec + DuckDB silver) finished and verified; task 9 (CDC) started next to task 3.
- 2026-12-20: task 4 (Rust bronze) finished and verified; task 5 (silver spec + DuckDB) started next to task 3.
- 2026-12-20: task 1 (OLTP simulator) finished and verified; task 3 (Spark bronze) started next to task 4.
- 2026-12-20: checkpoint mechanism (`scripts/checkpoint.sh`, auto-save every 10 min) and `scripts/dev-services.sh`; task 4 (Rust bronze) started next to task 1.
- 2026-12-20: task 2 (DuckDB bronze) finished by the main session while task 1 runs: Dockerfile (uv via PyPI, extensions baked, proxy CA as build secret), Makefile, README, AGENTS.md.
- 2026-12-20: switched from 9 parallel agents (stopped twice by usage limits) to one task at a time.
