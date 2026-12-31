# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository Overview

A data platform that runs locally (kind + MinIO) and on AWS (EKS + S3 + RDS) with the same
pipelines: simulated OLTP sources → bronze extraction (DuckDB / Spark / Rust) and CDC
(Debezium + Delta applier) → S3 lake → silver curation (DuckDB / Spark / Rust) →
gold tables (DuckDB). Airflow on Kubernetes orchestrates it, with Helm charts, Terraform and GitHub
Actions.

Start with [docs/architecture.md](docs/architecture.md) (flow, decisions, glossary, what does
not exist yet) and [README.md](README.md) (diagram, engine guide, quickstart, doc map),
[AGENTS.md](AGENTS.md) (rules for agents: contract, checklist, checkpoints, no secrets)
and [docs/CHECKLIST.md](docs/CHECKLIST.md) (open points, component status). Each component folder has
its own `README.md` and `AGENTS.md`; read them before editing it.

New session on a new machine: AGENTS.md, "Starting in a cloud session". What the owner has been
asked or has decided: docs/QUESTIONS.md, and docs/CHECKLIST.md, "Decisions". Tasks for people and assistants that wait
for a yes: docs/self-service-plan.md.

## Components

| Folder | What |
|--------|------|
| `oltp_simulator/` | PostgreSQL `commerce` + MySQL `operations` schema, seed and workload |
| `processors/{duckdb,spark,rust}/bronze/` | bronze: DB table/query → Parquet ([BRONZE_JOB_SPEC.md](processors/BRONZE_JOB_SPEC.md)) |
| `processors/{duckdb,spark,rust}/silver/` | silver: bronze → curated Parquet ([SILVER_JOB_SPEC.md](processors/SILVER_JOB_SPEC.md)) |
| `processors/duckdb/gold/` | gold: several silver tables + one SQL query → one small Parquet table ([GOLD_JOB_SPEC.md](processors/GOLD_JOB_SPEC.md)) |
| `processors/silver_conformance/` | runs the same silver jobs on the three engines against golden files |
| `cdc/` | Debezium connectors, Kafka Connect image, `cdc-applier` (Kafka → Delta silver) |
| `lineage/` | command line tool: where a column or a row comes from, and which tables and dashboards use a column |
| `analytics/` | table descriptions (what each silver and gold table and column means, its owner), dashboards on gold, and the jobs that bring them to Trino and Metabase |
| `api/` | numbers of the gold tables for applications: one file in `analytics/apis/` per API; answers only on its own computer |
| `quality/` | dbt tests on finished tables, no models; each night on the eight live tables, results stored in the lake |
| `airflow/` | YAML → DAG factory (`dags/dag_factory/`), pipelines in `dags/domains/<domain>/` |
| `k8s/` | Helm charts and [RUNTIME_CONTRACT.md](k8s/RUNTIME_CONTRACT.md) (names shared by charts, Terraform, pipelines) |
| `terraform/` | AWS + local kind environments |
| `e2e/` | end-to-end test: runs `commerce__lake_daily` on kind and compares the lake with the sources |
| `e2e/cdc/` | end-to-end test of CDC on kind: changes both databases and compares silver with them |
| `e2e/observability/` | end-to-end test of the alerts on kind: breaks a pipeline and CDC and checks that the alerts arrive |
| `portal/` | self-service data portal: pages (React, TypeScript) and a server (Python) that reads this repository |
| `ci/`, `.github/` | CI/CD registry `ci/components.toml`, scripts, workflows |
| `tests/dag_factory/`, `tests/pipeline_check/` | tests of the Airflow DAG factory, and of `check-pipelines` |

Every component follows [docs/component-contract.md](docs/component-contract.md):
`make -C <folder> lint | test-unit | test-integration | image | clean`.

## Common Commands

```bash
scripts/dev-services.sh setup       # new machine: install PostgreSQL and MySQL, start them and Docker
scripts/dev-services.sh up          # start PostgreSQL :5432, MySQL :3306 and Docker
make components                     # list components (from ci/components.toml)
make lint test-unit                 # all components; COMPONENTS="airflow cdc" for a subset
make -C <folder> test-integration   # one component's integration tests
make check-docs                     # links, commands and diagrams in the docs
make image IMAGE_TAG=dev            # build every image
scripts/checkpoint.sh save "msg"    # snapshot the working tree (refs/checkpoints/*)

# Airflow DAG factory
make -C airflow airflow-venv        # once: Airflow 2.11.0 / Python 3.12 venv
make -C airflow check-pipelines     # one line per mistake in the pipelines; FILE=... for one
make -C airflow test-unit           # YAML validation + DAG building
make -C airflow test-integration    # parse DAGs inside apache/airflow:2.11.0
```

## Rules (summary of AGENTS.md)

- Airflow only orchestrates: new pipelines are YAML, compute runs in processor images.
- Job specs and runtime names are contracts: change all implementations together.
- A gold table or dashboard follows [docs/business-rules.md](docs/business-rules.md); changing a rule there needs the owner.
- No secrets in code, images, job files or pipelines.
- A finished task updates docs/CHECKLIST.md and the component's AGENTS.md.
- One open point per PR; its description always has What, Why and Reference docs, and the
  change is recorded in the touched AGENTS.md (AGENTS.md, "Pull requests").
- Decisions of the owner go to the agent `owner-delegate` first (AGENTS.md, "Rules"): it merges, answers questions and chooses the next task, within
  the limits of [its page](.claude/agents/owner-delegate.md). The owner looks once a week.
- At most two tasks at a time, unless the owner names more; commit and push only for a task that the owner or the delegate chose.
