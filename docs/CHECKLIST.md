# Build checklist

At most two tasks run at a time. **Every finished task updates this file** (status, what
exists, what is missing, a log line) and its component's `AGENTS.md`.

Progress is never lost: `scripts/checkpoint.sh` snapshots the whole working tree into
`refs/checkpoints/*` every 10 minutes (`scripts/checkpoint.sh list | restore`), and
`scripts/dev-services.sh up` restores the test services after a machine restart.

Legend: ✅ done · 🟡 in progress (partial) · ⬜ not started

| # | Component | Folder | Status | What exists | What is missing |
|---|-----------|--------|--------|-------------|-----------------|
| 0 | Airflow DAG factory | `airflow/` | ✅ | single DAG file, YAML domains, operator factory, 51 tests, Makefile, README, AGENTS.md | example pipelines using the processors (task 11) |
| 1 | OLTP simulator | `oltp_simulator/` | ✅ | PG commerce (9 tables) + MySQL operations (9 tables), seed (scale 1 = 54k rows in 3.4 s), 16 workload scenarios (~20 tx/s, up to ~500), compose, image (232 MB); 68 unit + 13 integration tests pass (re-run by main session); lint clean; Makefile, README, AGENTS.md | review: dual-DB writes not atomic (MySQL then PG); add to CI matrix |
| 2 | Bronze DuckDB | `processors/duckdb/bronze/` | ✅ | full spec; 154 unit + 26 integration tests pass; lint (ruff, mypy) clean; image builds (725 MB), e2e run OK; Makefile, README, AGENTS.md | review: image size |
| 3 | Bronze Spark | `processors/spark/bronze/` | ✅ | full spec on PySpark 4.1.4 / JRE 21, pinned JDBC + hadoop-aws jars, parallel JDBC reads incl. date/timestamp ranges; 164 unit + 18 integration tests pass (re-run by main session); mypy --strict clean; image + image tests; Makefile, README, AGENTS.md | review: image 2.6 GB (AWS SDK bundle), ~5 s JVM start, extra S3 copy (magic committer); spec: failure JSON line + run_id |
| 4 | Bronze Rust | `processors/rust/bronze/` | ✅ | full spec (binary COPY for PG, binary protocol MySQL, object_store), TLS via engine_options.rust.tls; 71 unit + 6 integration suites pass (re-run by main session); clippy -D warnings clean; distroless image 65.6 MB, e2e OK; Makefile, README, AGENTS.md | spec: add `source.tls`, source-type metadata; S3 files capped at 4 GiB |
| 5 | Silver (spec + DuckDB) | `processors/SILVER_JOB_SPEC.md`, `processors/duckdb/silver/` | ✅ | spec (fixed step order, strict casts, quality rules with fail/quarantine/drop/warn + thresholds, audit + record hash, 5 modes incl. merge); DuckDB engine with pyarrow I/O (no extensions); 108 unit + 6 integration tests pass (re-run by main session); image 515 MB; Makefile, README, AGENTS.md | subnormal-double hashing note for Rust; spec mentions conformance suite (task 8) |
| 6 | Silver Spark | `processors/spark/silver/` | ✅ | lint, 84 unit, 68 integration, image 2.6 GB, test-image 2 | spec note "all output columns nullable" not in SILVER_JOB_SPEC; S3 copy per file; not run on a cluster |
| 7 | Silver Rust | `processors/rust/silver/` | ✅ | Rust + Arrow, DataFusion 56 for SQL texts only; clippy clean, 61 unit + 3 S3 integration pass (re-run by main session); distroless image 178 MB; row+hash identical to DuckDB on 7 jobs; README/AGENTS | in-memory only (no spill), merge rewrites table; YAML 1.2 yes/no; -0.0 tie order in dedup; Decimal256/nested passthrough; no private CA for MinIO; bronze Dockerfile CARGO_BUILD_JOBS empty-arg bug |
| 8 | Silver conformance | `processors/silver_conformance/` | ✅ (all divergences fixed in 14.4/14.5) | 30 cases / 38 runs per engine, golden files + spec-computed hashes; lint, 109 unit, 85 integration pass + 5 strict xfail on all 3 engines (local and docker runners; re-run by main session) | divergences: Spark rejects ns timestamps, Spark widens unsigned ints, subnormal-double hash text (spec vs 15/16/17 rule) needs a spec decision; no S3 case; Spark run ~7 min |
| 9 | CDC (Debezium + applier) | `cdc/` | ✅ | Debezium 3.8 + Kafka 4.4 Connect image, Delta applier; lint, 80 unit, 19 integration (+1 skip); latency p50 ~0.5 s; README/AGENTS/CDC_SPEC/design/runbook | first integration run after the agent finished gave 20 setup errors, rerun passed: check for flaky infra startup; Airflow YAML, CI, k8s Strimzi, Terraform IAM/ACLs to add; no MSK IAM; JSON only |
| 10 | Kubernetes charts | `k8s/` | ✅ (smoke pending) | 8 Helm charts + common library (runtime/namespaces/IRSA SAs/netpol, minio, oltp-simulator, kafka via Strimzi + Debezium, cdc-applier, airflow official chart, metabase, processor-job); pinned tools; 24 helm lint + 368 kubeconform-valid resources; 69 helm-unittest pass; README/AGENTS | kind smoke cannot start a control plane in this sandbox (kubeadm wait-control-plane timeout) — run in CI; follow-ups: airflow 2.7.3→2.11.0 + pod securityContext default; processors fall back to AWS_ENDPOINT_URL_S3/AWS_REGION env; cdc DB user cdc_debezium vs debezium; Strimzi-based connect image for AWS; Terraform: secrets, wait=false, role names |
| 11 | Terraform | `terraform/` | ✅ (local apply pending) | 15 modules (network, eks, lake, registry, irsa_role, iam_workloads, databases, kafka, secrets, k8s_secrets, platform, github_oidc, state_backend, local_cluster, aws_stack) + envs bootstrap/local/aws-dev/aws-prod; lint (fmt, validate x19, tflint, trivy 0 high) + 66 mocked terraform tests pass (re-run by main session via provider mirror); GitHub OIDC roles plan/apply/ecr-push | local kind apply blocked by sandbox (run in CI); first AWS apply needs enable_platform=false; manual: MySQL binlog retention, CREATE DATABASE metabase; MSK IAM not in cdc images; RUNTIME_CONTRACT: bucket hash suffix + quarantine prefix/LAKE_QUARANTINE_URI |
| 12 | CI/CD | `.github/`, `ci/` | ✅ (not yet run on GitHub) | .github/workflows ci/cd/release/deploy + reusable workflows + composite actions; ci/components.toml matrix, change detector, test services (compose, WAL/GTID flags), image publish GHCR→ECR promote by digest, Trivy scan, attestations; lint (actionlint/shellcheck/yamllint/zizmor/ruff) + 120 pytest + 3 node tests pass (re-run by main session) | needs GitHub vars AWS_*_ACCOUNT_ID, AWS_REGION, TF_STATE_BUCKET, TF_STATE_KMS_KEY_ARN; environments aws-dev, aws-prod (reviewers); rulesets script; ecr-push role trusts v* not <component>/v*; single image_tag; prod needs self-hosted runner |
| 13 | Integration | root, `airflow/dags/domains/`, `scripts/` | ✅ | `scripts/checkpoint.sh`, `scripts/dev-services.sh`; root README.md (architecture, engine guide, quickstart, repo/doc map), AGENTS.md, CLAUDE.md (whole repo), Makefile (delegates the 5 targets to ci/components.toml, `COMPONENTS=`); `.pre-commit-config.yaml` moved to root; DAGs commerce__lake_daily (DuckDB/Spark/Rust bronze → silver, --job-json), commerce__cdc_apply (--once), commerce__cdc_maintenance; factory: `config_map` volumes, default restricted pod/container security context; airflow 62 unit (Airflow venv) + test-integration (4 DAGs, 0 import errors), ci 120 unit + lint pass | not run on a cluster; DuckDB/Spark processors ignore AWS_ENDPOINT_URL_S3 (MinIO needs job s3 block); CDC DAGs need airflow-pod-launcher RBAC in ns `cdc` and once-mode applier; Variable data_stack_image_tag not set by the airflow chart; no LAKE_QUARANTINE_URI so examples use no quarantine; root `pytest` needs kaggle.json |
| 14 | Review + fixes | all | ✅ | | code review, per-component gaps list, fixes, final test run, tree |

## Task 14: review gaps (fix one by one, max two at a time)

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
| 15.7 | oltp_simulator | 36 | 19 | ✅ 225 findings → 0; seed split into ledger/orders/dataset with identical output (dataset hash checked); CommandRunner, ProgressReporter; 68 unit + 13 integration + image smoke pass. Follow-up: unit test pinning the dataset hash |
| 15.8 | cdc/applier | 24 | 12 | ✅ 279 findings → 0; ruff + flake8 in `make lint`; MergeSourceBuilder, MergePlanner, PartitionPositions, KafkaRecord, ApplierCommand, InstanceRenderer; `InvalidJobError`; 80 unit + 19 integration (+1 skip) pass; cdc-connect rebuild only verifiable in CI (Alpine CDN blocked here) |
| 15.9 | ci/scripts | 9 | 6 | ✅ 65 ruff + 6 flake8 (+7 unformatted) → 0; ci/pyproject full rule set (line 110), `ci/.flake8`, flake8 in `make -C ci lint`; `_RegistryParser`, token-based `glob_to_regex`, `ChangeDetector`, `DiffUnavailableError`, release_info helpers; outputs/exit codes diffed against HEAD; lint + 120 unit + 1 Docker integration pass |
| 15.10 | Rust bronze + silver (clippy pedantic, naming, comments) | | | ✅ clippy pedantic 218 → 0 (bronze), 214 → 0 (silver); functions ≤ 60 lines (clippy.toml); 4 crate-wide allows with reasons; bronze 71 unit + 6 integration, silver 62 unit + 3 integration + conformance 30 (rust) pass |
| 15.11 | Final full test run | | | ✅ 2026-12-21: `make lint test-unit` ok for all 13 components; integration: airflow 0 import errors, oltp 13, duckdb bronze 26 / silver 6, rust bronze 6 / silver 3, spark bronze 18 / silver 75, cdc 19 (+1 skip; cdc-connect image reused, Alpine CDN blocked here), ci 1, conformance 90 on 3 engines |

## TODO: CI items to fix later (parked 2026-12-21, not retried)

| ID | CI check (PR #1) | Cause | Fix to make | Blocked on |
|---|---|---|---|---|
| T1 | `k8s / test-integration` | Docker Hub no longer serves `minio/minio`; `quay.io/minio/minio` answers `unauthorized` (MinIO stopped free images) | point `k8s/charts/minio/values.yaml` and `k8s/scripts/kind-smoke.sh` at a pullable S3 server. Candidate `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` + `pgsty/mc:RELEASE.2026-12-16T00-00-00Z` (Pigsty community build; local smoke test passed: server up, `mc mb`/`mc ls` OK) | owner decision on using an unofficial image |
| T2 | `terraform / test-integration` | same MinIO image (the local env installs the `minio` chart; the helm release hangs on the image pull until the job is cancelled) | same as T1 | T1 |
| T3 | `cdc / image` (cdc-connect) | not yet confirmed green after `apk upgrade` (brotli CVE); Alpine CDN is blocked in the dev sandbox | ✅ green on run 50822892934 (cb6991f) | — |
| T4 | `spark-bronze / image`, `spark-silver / image` | netty 4.2.7 inside pyspark's own jars (CVE-2026-75595) | ✅ green on run 50826113696 (671a9c4) with the dated exception (exp 2027-03-31); remove when pyspark ships netty ≥ 4.2.17 | — |

Rule: these are not re-run or worked around until their "Blocked on" clears. Never skip or disable the tests to get green.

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
