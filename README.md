# data_stack

A small, complete data platform you can run on a laptop (kind + MinIO) and on AWS (EKS +
S3 + RDS + MSK) with the same pipelines:

- **Sources**: a simulated retailer (`oltp_simulator/`): PostgreSQL `commerce` (customers,
  products, orders, payments) and MySQL `operations` (warehouses, inventory, shipments),
  with a continuous transactional workload.
- **Bronze**: batch extraction of tables/queries to Parquet, with one job spec and three
  interchangeable engines: DuckDB, Spark and Rust.
- **CDC**: Debezium on Kafka Connect streams every change; the `cdc-applier` merges them
  into silver Delta tables (exactly-once, ~0.5 s latency, or `--once` from Airflow).
- **Silver**: curation (rename, clean, cast, filter, deduplicate, quality rules,
  quarantine, audit hash) with one job spec and the same three engines, checked against
  each other by a conformance suite.
- **Gold**: small tables of totals, each built by one SQL query with DuckDB: sales per day, sales
  per product, delivery times. What the numbers mean: [docs/business-rules.md](docs/business-rules.md).
- **Orchestration**: Airflow, whose DAGs are generated from YAML and only start processor
  images as Kubernetes pods.
- **Platform**: Helm charts (`k8s/`), Terraform for AWS and for the local kind cluster
  (`terraform/`), GitHub Actions CI/CD (`.github/`, `ci/`).

New here? Read [docs/architecture.md](docs/architecture.md) first. Status and open points:
[docs/CHECKLIST.md](docs/CHECKLIST.md). AI agents start at [AGENTS.md](AGENTS.md).

## Architecture

```mermaid
flowchart LR
  subgraph sources["Sources: oltp_simulator/"]
    PG[(PostgreSQL<br/>commerce)]
    MY[(MySQL<br/>operations)]
  end

  subgraph batch["Batch: processors/"]
    BZ["bronze job<br/>DuckDB, Spark or Rust"]
    SL["silver job<br/>DuckDB, Spark or Rust"]
    GL["gold job<br/>DuckDB"]
  end

  subgraph stream["CDC: cdc/"]
    DBZ[Debezium on<br/>Kafka Connect] --> K[(Kafka)] --> AP[cdc-applier]
  end

  subgraph lake["Lake: S3 on AWS, MinIO locally"]
    BR[(bronze<br/>Parquet)]
    SV[(silver<br/>Parquet from jobs<br/>Delta from CDC)]
    GD[(gold<br/>Parquet)]
  end

  sources -->|snapshot or query| BZ --> BR --> SL --> SV
  SV -->|Parquet tables only| GL --> GD
  sources -->|WAL / binlog| DBZ
  AP --> SV
  AF{{"Airflow: airflow/<br/>DAGs from YAML"}} -.->|starts pods| batch
  sources --> MB[Metabase]
```

Where it runs: every box is a container on Kubernetes (kind locally, EKS on AWS), installed
by the Helm charts in `k8s/`, which Terraform (`terraform/`) applies and GitHub Actions
(`.github/`, `ci/`) tests, publishes and deploys. The `cdc-applier` normally runs
continuously; Airflow can run it with `--once` instead.

SQL on the gold tables, and on the clean ones without personal columns, works on a laptop, with an optional [Trino pod](k8s/charts/trino/README.md).

With it, Metabase gets a [dashboard on gold](analytics/README.md#dashboards) from a file in Git.

**Not built yet:** SQL on the lake, and dashboards on gold, on AWS. There Metabase connects to the source databases.

The full walk-through, with one order followed from the database to gold, and the
glossary: **[docs/architecture.md](docs/architecture.md)**.

Every processor and service runs as a container in Kubernetes. The names that pipelines
use (namespaces, service accounts, `lake-config`, `db-*` secrets, images) are fixed by
[k8s/RUNTIME_CONTRACT.md](k8s/RUNTIME_CONTRACT.md) and are the same on kind and EKS; only
the values behind them differ.

## Choosing an engine

This is about bronze and silver; gold runs on DuckDB only
([GOLD_JOB_SPEC.md](processors/GOLD_JOB_SPEC.md)). All three engines of a layer accept the same job
file and produce the same rows, column names and types ([BRONZE_JOB_SPEC.md](processors/BRONZE_JOB_SPEC.md),
[SILVER_JOB_SPEC.md](processors/SILVER_JOB_SPEC.md)), so switching engine is changing the
`image:` of a task.

| | DuckDB | Spark | Rust |
|---|---|---|---|
| Use for | small and medium tables (up to a few GB), the default | large tables: parallel JDBC reads (`engine_options.spark.partition_column` / `num_partitions`), data that does not fit one pod | hot paths: fastest start, lowest memory, many small jobs |
| Start-up | < 1 s | ~5 s (JVM) | milliseconds |
| Memory | moderate (spills to disk) | high (driver + executors, 2 GiB+) | lowest for bronze (streams batches); silver is in-memory (no spill) |
| Image | ~500-700 MB | ~2.6 GB | 65 MB (bronze) / 178 MB (silver), distroless |
| Notes | the reference engine; pyarrow I/O | local mode in a pod, can scale out | MySQL binary protocol, PG binary COPY |

Rule of thumb: start with DuckDB; move a table to Spark when it no longer fits a pod or
needs parallel reads; use Rust when start-up time or memory per job matters most. For
tables with frequent updates and deletes use CDC instead of batch merges.

## Demo

The whole platform on your computer, on a small kind cluster of its own, with a script to present it:
**[docs/demo.md](docs/demo.md)**.

```bash
make demo          # databases, lake, Airflow, and one run of the pipeline up to gold
make demo-full     # the same, with CDC, Prometheus and Grafana
make demo-down     # remove it
```

## Quickstart

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/), Python 3.12, `make`; Rust and a
JDK for the Rust and Spark components; kind/helm/kubectl (pinned by `make -C k8s tools`).

```bash
scripts/dev-services.sh setup     # once, on Ubuntu 24.04: install the databases (elsewhere: ci/scripts/test-services.sh up)
scripts/dev-services.sh up        # PostgreSQL (logical WAL) :5432, MySQL (binlog, GTID) :3306, Docker
make components                   # list the components (from ci/components.toml)
make lint test-unit               # every component (keeps going, prints the failures)
make test-unit COMPONENTS="airflow duckdb-bronze"   # some of them (names or folders); a misspelled name stops with an error
make test-integration COMPONENTS=cdc                # needs scripts/dev-services.sh
make image IMAGE_TAG=dev          # build every image (docs/component-contract.md)
make -C oltp_simulator help       # any component directly
```

Local platform on kind (details: [k8s/README.md](k8s/README.md#quickstart-on-kind), or
Terraform: [terraform/envs/local](terraform/README.md#local-environment)):

```bash
make -C k8s tools deps && export PATH=$PWD/k8s/.bin:$PATH
sed "s#REPO_ROOT#$PWD#" k8s/kind/cluster.yaml > /tmp/kind.yaml
kind create cluster --config /tmp/kind.yaml                  # cluster "data-stack"
for c in duckdb-bronze spark-bronze rust-bronze duckdb-silver spark-silver rust-silver duckdb-gold quality-checks cdc-applier oltp-simulator; do
  kind load docker-image "$c:dev" --name data-stack          # after make image
done
# then the charts in install order (k8s/README.md): pipeline-runtime, minio, oltp-simulator,
# kafka, cdc-applier, airflow, trino (optional), metabase, observability (optional)
kubectl -n airflow port-forward svc/airflow-webserver 8080:8080   # DAG commerce__lake_daily
```

## Example pipelines

[airflow/dags/domains/commerce/](airflow/dags/domains/commerce/):

| DAG | What |
|-----|------|
| `commerce__lake_daily` | bronze snapshots of `sales.products`, `operations.warehouses` (DuckDB), `sales.orders` (Spark, parallel JDBC), `operations.shipment_events` (Rust), then silver curation of each with the matching silver engine. The same for the other tables that gold reads (`categories`, `order_items`, `refunds`, `shipments`), and then the three gold tables ([what is in each layer](processors/README.md#what-is-in-each-layer)) |
| `commerce__cdc_apply` | `cdc-applier --once` every 15 min for both sources (paused; for once-mode clusters) |
| `commerce__cdc_maintenance` | nightly `cdc-applier --maintenance` (compaction, vacuum, merge of the change log files) |
| `commerce__live_checks` | nightly `quality-checks` on the eight live tables: keys, and messages without a parcel ([quality/](quality/README.md); paused) |

## Repository map

```
.
├── tests/                    tests of the Airflow DAG factory and of the check of the pipelines
├── oltp_simulator/           PostgreSQL + MySQL source simulator (schema, seed, workload)
├── processors/
│   ├── BRONZE_JOB_SPEC.md    bronze job contract (all engines)
│   ├── SILVER_JOB_SPEC.md    silver job contract (all engines)
│   ├── GOLD_JOB_SPEC.md      gold job contract (DuckDB only)
│   ├── duckdb/{bronze,silver,gold}/
│   ├── spark/{bronze,silver}/
│   ├── rust/{bronze,silver}/
│   └── silver_conformance/   cross-engine golden tests
├── cdc/                      Debezium connectors, Kafka Connect image, cdc-applier (Delta)
├── analytics/                table definitions, dashboards, the jobs for Trino and Metabase, and the check for new columns
├── airflow/                  DAG factory (YAML -> DAGs), domains/, compose stack
├── k8s/                      Helm charts + RUNTIME_CONTRACT.md
├── terraform/                modules + envs (bootstrap, local, aws-dev, aws-prod)
├── e2e/                      end-to-end tests on kind: a batch pipeline from database to gold, CDC in e2e/cdc,
│                             the alerts in e2e/observability; the demo in e2e/demo
├── quality/                  checks on finished tables, with dbt; the results are stored for the portal
├── lineage/                  where a column or a row comes from, and what uses it (command line tool)
├── api/                      numbers of the gold tables for applications; only on its own computer, no keys yet
├── portal/                   self-service data portal: the real tables, and forms with sample data
├── ci/, .github/             CI/CD registry (components.toml), scripts, workflows
├── metabase/                 Metabase compose for local BI
├── scripts/                  dev-services.sh, checkpoint.sh
├── docs/                     architecture.md, business-rules.md, ROADMAP.md, CHECKLIST.md, GAPS.md, component-contract.md, code-style.md
└── Makefile                  delegates lint/test-unit/test-integration/image/clean
```

## Documentation

Every document of the repository, grouped by what you want to do: [docs/README.md](docs/README.md).
Questions that wait for the owner: [docs/QUESTIONS.md](docs/QUESTIONS.md). Proposals to decide, one card per task:
[docs/self-service-plan.md](docs/self-service-plan.md).

| Area | For people | For agents |
|------|-----------|------------|
| Overview | [docs/architecture.md](docs/architecture.md), [docs/CHECKLIST.md](docs/CHECKLIST.md) (status, open points), [docs/GAPS.md](docs/GAPS.md) (what is missing and why), [docs/ROADMAP.md](docs/ROADMAP.md) (what comes next) | [AGENTS.md](AGENTS.md) |
| Security | [SECURITY.md](SECURITY.md): how to report a weakness, and what is known | [AGENTS.md](AGENTS.md) |
| Business rules | [docs/business-rules.md](docs/business-rules.md): what the numbers in gold tables and dashboards mean | [AGENTS.md](AGENTS.md) |
| Gold tables and dashboards | [analytics/README.md](analytics/README.md): the columns, their types and their meaning, the dashboards, and how Trino and Metabase get them | [AGENTS.md](analytics/AGENTS.md) |
| Conventions | [docs/component-contract.md](docs/component-contract.md), [docs/code-style.md](docs/code-style.md), [PR template](.github/pull_request_template.md) | [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md) |
| OLTP simulator | [oltp_simulator/README.md](oltp_simulator/README.md) | [AGENTS.md](oltp_simulator/AGENTS.md) |
| Processors | [processors/README.md](processors/README.md) | [AGENTS.md](processors/AGENTS.md) |
| Bronze spec | [processors/BRONZE_JOB_SPEC.md](processors/BRONZE_JOB_SPEC.md) | |
| Silver spec | [processors/SILVER_JOB_SPEC.md](processors/SILVER_JOB_SPEC.md) | |
| Gold spec | [processors/GOLD_JOB_SPEC.md](processors/GOLD_JOB_SPEC.md) | |
| DuckDB bronze / silver | [bronze](processors/duckdb/bronze/README.md) · [silver](processors/duckdb/silver/README.md) | [bronze](processors/duckdb/bronze/AGENTS.md) · [silver](processors/duckdb/silver/AGENTS.md) |
| Spark bronze / silver | [bronze](processors/spark/bronze/README.md) · [silver](processors/spark/silver/README.md) | [bronze](processors/spark/bronze/AGENTS.md) · [silver](processors/spark/silver/AGENTS.md) |
| Rust bronze / silver | [bronze](processors/rust/bronze/README.md) · [silver](processors/rust/silver/README.md) | [bronze](processors/rust/bronze/AGENTS.md) · [silver](processors/rust/silver/AGENTS.md) |
| DuckDB gold | [gold](processors/duckdb/gold/README.md) | [gold](processors/duckdb/gold/AGENTS.md) |
| Silver conformance | [processors/silver_conformance/README.md](processors/silver_conformance/README.md) | [AGENTS.md](processors/silver_conformance/AGENTS.md) |
| CDC | [cdc/README.md](cdc/README.md), [CDC_SPEC.md](cdc/CDC_SPEC.md), [design](cdc/docs/design.md), [runbook](cdc/docs/runbook.md) | [AGENTS.md](cdc/AGENTS.md) |
| Airflow | [airflow/README.md](airflow/README.md), [DAG_DEVELOPMENT_GUIDE.md](airflow/DAG_DEVELOPMENT_GUIDE.md) | [AGENTS.md](airflow/AGENTS.md) |
| Kubernetes | [k8s/README.md](k8s/README.md), [RUNTIME_CONTRACT.md](k8s/RUNTIME_CONTRACT.md) | [AGENTS.md](k8s/AGENTS.md) |
| Terraform | [terraform/README.md](terraform/README.md) | [AGENTS.md](terraform/AGENTS.md) |
| End-to-end tests | [batch](e2e/README.md) · [CDC](e2e/cdc/README.md) · [alerts](e2e/observability/README.md) | [batch](e2e/AGENTS.md) · [CDC](e2e/cdc/AGENTS.md) · [alerts](e2e/observability/AGENTS.md) |
| Checks on finished tables | [quality/README.md](quality/README.md) | [AGENTS.md](quality/AGENTS.md) |
| Lineage | [lineage/README.md](lineage/README.md) | [AGENTS.md](lineage/AGENTS.md) |
| Numbers for applications | [api/README.md](api/README.md) | [AGENTS.md](api/AGENTS.md) |
| Data portal | [portal/README.md](portal/README.md) | [AGENTS.md](portal/AGENTS.md) |
| CI/CD | [ci/README.md](ci/README.md), [.github/README.md](.github/README.md) | [ci/AGENTS.md](ci/AGENTS.md) · [.github/AGENTS.md](.github/AGENTS.md) |
| Terraform environments | [terraform/envs/README.md](terraform/envs/README.md) | [AGENTS.md](terraform/envs/AGENTS.md) |
| Airflow pipeline tests | [tests/README.md](tests/README.md) | [AGENTS.md](tests/AGENTS.md) |
| Developer scripts | [scripts/README.md](scripts/README.md) | [AGENTS.md](scripts/AGENTS.md) |
| Metabase (Compose) | [metabase/README.md](metabase/README.md) | [AGENTS.md](metabase/AGENTS.md) |

## License

[Apache 2.0](LICENSE). The tools that the platform installs and the libraries that it uses keep their own licenses.
