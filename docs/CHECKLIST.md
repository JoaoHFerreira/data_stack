# Status and open points

Read [Open points](#open-points) for what is left and [Components](#components) for what each
part does and what it lacks. Below them is the build history, kept as a record: **do not take
numbers or "next" steps from it**.

Legend: ✅ done · 🟡 in progress · ⬜ not started

## Open points

| ID | What | Needs | Status |
|---|---|---|---|
| O1 | First AWS deployment (dev, then prod) | the owner: AWS account IDs, repository variables and environments ([ci/README.md](../ci/README.md#github-settings-to-configure)); prod also a self-hosted runner. First apply with `enable_platform=false`, then MySQL binlog retention and `CREATE DATABASE metabase` by hand | ⬜ |
| O5 | Kafka on MSK with IAM login | support in the Connect image and the applier; until then SCRAM or TLS | ⬜ if MSK is used |
| O6 | Gold layer and a query engine on the lake | a design; today Metabase reads the source databases | ⬜ |
| O7 | Remove the Trivy exception for CVE-2026-75595 | pyspark with netty ≥ 4.2.17; the exception expires on 2027-03-31 | ⬜ |
| O8 | Conformance suite runs no engine in CI: every case is skipped | build the engines in its CI job; fail when a requested engine is missing | ⬜ |
| O9 | `main` is not protected | the owner: adapt `ci/rulesets/` to one maintainer, then apply it | ⬜ |
| O10 | Committed local files: `airflow/.env`, `.coverage`, `.terraform/` | untrack them, and check it in CI | ⬜ |
| O12 | Dependabot misses `cdc/applier` and `metabase/`; stale Airflow 2.7.3 notes | configuration and docs | ⬜ |
| O13 | Spark silver has no test that `jars.lock` matches pyspark's Hadoop | the test bronze has | ⬜ |
| O14 | README.md and AGENTS.md for `terraform/envs/`, `processors/`, `tests/`, `scripts/`, `metabase/` | writing them | ⬜ |
| O15 | No license | the owner's choice | ⬜ |
| O16 | CDC in Kubernetes: the signal and heartbeat tables are not in the PostgreSQL publication, so a table cannot be reloaded | a change in the simulator's publication, and a test with its schema | ⬜ |
| O17 | Data quality: rejected rows are dropped, results are not kept, CDC has no rules | `quarantine` in the pipelines and a results table first; the rest is roadmap chapter 2 | ⬜ |
| O18 | No demo of the whole platform | the owner: where it runs; then one command, a dashboard and a script | ⬜ |
| O19 | No index for agents | `docs/README.md`, and links to the nested AGENTS.md files | ⬜ |
| O30 | The data portal reads the files of this repository, and no tool yet: no rows, no freshness, no requests | one connection at a time, in the order of [portal-connections.md](detailed-todo/portal-connections.md) | ⬜ |

Evidence and proposed fixes for O8 to O19: [GAPS.md](GAPS.md).

## Waiting for the owner

| Question | Recommendation |
|---|---|
| Is there an AWS account for the dev environment? | needed for O1 and for the rest of roadmap chapter 1 |
| Order of the roadmap chapters, and who uses the platform first | [ROADMAP.md](ROADMAP.md#to-decide) |
| License, number of maintainers, when to start lineage, Athena or ClickHouse, where the demo runs | [GAPS.md](GAPS.md#questions-for-the-owner) |
| Redis 8 or 7.2 for Airflow's docker compose (PR #2 moved it to 8) | 7.2: Airflow's own compose file stays there because of Redis's license change. Local use only |
| Close PR #4 (Spark 4.3)? | yes: it needs Hadoop 3.5 jars, fails the compatibility test, and its Netty 4.2.13 still has CVE-2026-75595 |

## Decisions

| Date | Decision |
|---|---|
| 2026-12-21 | Reliability of every data pillar comes before the agent layer; each roadmap chapter is discussed before it starts |
| 2026-12-21 | One pull request per open point, with What, Why and Reference docs, and the change recorded in AGENTS.md |
| 2026-12-21 | Local and CI lake: Pigsty's community build of MinIO, because MinIO no longer publishes free images |
| 2026-12-21 | Code style: object oriented, semantic names, comments only for decisions ([code-style.md](code-style.md)) |
| 2026-12-22 | The Kaggle downloader is not part of the platform any more: CLI, pipeline and image removed (this closed O11) |
| 2026-12-22 | The end-to-end test runs on every pull request that affects it, not only on `main` and at night |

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
| Airflow DAG factory | `airflow/` | ✅ | One DAG file builds every DAG from YAML; operator factory; pipelines for `commerce`; Airflow 2.11.0 | — |
| OLTP simulator | `oltp_simulator/` | ✅ | PostgreSQL `commerce` and MySQL `operations`, 9 tables each; repeatable seed with pinned digests; 16 workload scenarios | writes to the two databases are not one transaction |
| Bronze DuckDB | `processors/duckdb/bronze/` | ✅ | Full bronze spec; the default for small and medium tables | image about 725 MB |
| Bronze Spark | `processors/spark/bronze/` | ✅ | Full bronze spec; parallel JDBC reads for large tables | image about 2.6 GB; one extra copy per file on S3 |
| Bronze Rust | `processors/rust/bronze/` | ✅ | Full bronze spec; streams with little memory; 66 MB image | files on S3 up to 4 GiB; TLS only through `engine_options.rust.tls` |
| Silver spec, DuckDB | `processors/duckdb/silver/` | ✅ | [Silver spec](../processors/SILVER_JOB_SPEC.md) and its reference engine | — |
| Silver Spark | `processors/spark/silver/` | ✅ | Same results as DuckDB; for data that must spill to disk | image about 2.6 GB; one extra copy per file on S3 |
| Silver Rust | `processors/rust/silver/` | ✅ | Same results as DuckDB; 178 MB image | holds the data in memory; `merge` rewrites the table; no private CA for MinIO |
| Silver conformance | `processors/silver_conformance/` | 🟡 | Runs the same jobs on the three engines against golden files; no known differences | CI skips every engine (O8), so only manual runs prove it; local disk only, no S3 case |
| CDC | `cdc/` | ✅ | Debezium 3.8 on Kafka 4.4, applier into Delta, about 0.5 s end to end | no MSK IAM login (O5); never run against the simulator's schema (O16); JSON only; one applier per table |
| Kubernetes charts | `k8s/` | ✅ | 8 Helm charts and a shared library; smoke test on kind in CI | the smoke test covers runtime, MinIO and databases, with seed and workload, not Kafka; Airflow is covered by `e2e/` |
| End-to-end test | `e2e/` | ✅ | Airflow runs `commerce__lake_daily` on kind; bronze and silver are compared with the sources | compares primary keys, not values; one batch pipeline, no CDC, no AWS |
| Data portal | `portal/` | 🟡 | shows the real tables from the files of this repository: meaning, owner, schedule, rules, SQL, lineage by table. The forms and requests use sample data | connected to no running tool; no sign-in, so it listens on this computer only; no image or chart; no pull requests |
| Terraform | `terraform/` | ✅ | 15 modules; environments bootstrap, local, aws-dev, aws-prod; local environment applied on kind in CI | never applied on AWS (O1) |
| CI/CD | `.github/`, `ci/` | 🟡 | Pull requests: only affected components. `main`: build, scan, publish, sign, deploy | deployments not configured (O1) |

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
