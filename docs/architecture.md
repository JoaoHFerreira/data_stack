# Architecture

How the parts fit together, for a person or an AI agent new to the repository. The diagram is
in the [root README](../README.md#architecture); each part's own README has the details.

## The idea

Data from two operational databases is copied into a lake and cleaned, in layers:

- **bronze**: the source data as it was, without personal columns that nothing uses, plus where it came from and when.
- **silver**: typed, cleaned, deduplicated and checked data, still one table per source table.
- **gold**: small tables of totals that answer a business question, such as sales per day.

[What is in each layer](../processors/README.md#what-is-in-each-layer) lists the tables, and
[business-rules.md](business-rules.md) says what the numbers in gold mean.

There are two ways in. **Batch** jobs copy whole tables or queries on a schedule; a pipeline that only reads tables of the lake
can [wait for them](../airflow/README.md#waiting-for-tables) instead. **CDC**
(change data capture) follows every insert, update and delete within about a second, for
tables that change all the time. These decisions shape everything else:

| Decision | Why | Where it is fixed |
|---|---|---|
| One job spec per layer, three interchangeable engines (DuckDB, Spark, Rust) | a table can move to a bigger or leaner engine by changing the image, not the job | [BRONZE_JOB_SPEC.md](../processors/BRONZE_JOB_SPEC.md), [SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md); [silver_conformance](../processors/silver_conformance/README.md) proves the silver engines agree |
| Gold has one engine, DuckDB, and one job is one SQL query | a gold table is a small aggregate; one SQL dialect needs no portable subset | [GOLD_JOB_SPEC.md](../processors/GOLD_JOB_SPEC.md) |
| What a number means is decided by the owner and written once | two dashboards never disagree about what a sale is | [business-rules.md](business-rules.md) |
| Airflow only orchestrates; its DAGs are YAML | compute scales and fails on its own, and a new pipeline needs no Python | [airflow/README.md](../airflow/README.md) |
| The same names on a laptop and on AWS | pipelines do not change between environments, only the values behind the names | [RUNTIME_CONTRACT.md](../k8s/RUNTIME_CONTRACT.md) |

## Follow one order

**Source.** The [simulator](../oltp_simulator/README.md) inserts an order into
`sales.orders` in the PostgreSQL database `commerce`. Its shipment goes to the MySQL database
`operations`.

**Batch path**, DAG `commerce__lake_daily`
([YAML](../airflow/dags/domains/commerce/lake_daily.yaml)), every night:

1. The [DAG factory](../airflow/README.md) has turned the YAML into an Airflow DAG. Task
   `bronze_orders` starts a pod of the image `spark-bronze` in the namespace `data-pipelines`.
2. The pod gets a job as JSON (`--job-json`), the database password from a Kubernetes Secret
   and the lake address from the ConfigMap `lake-config`. It reads `sales.orders` in parallel
   and writes Parquet to `s3://<lake>/bronze/commerce/orders`, adding `_ingested_at` and
   `_source`.
3. Task `silver_orders` then runs `spark-silver`, which casts, cleans, deduplicates and checks
   the rows and writes them to `s3://<lake>/silver/commerce/orders`. Rows its rules reject go to
   `s3://<lake>/quarantine/commerce/orders` instead
   ([how to read them](../airflow/README.md#rejected-rows)).
4. Task `gold_daily_sales` waits for the silver tables it reads (`orders`, `order_items`, `refunds`).
   It runs `duckdb-gold`, whose query adds up the orders per day, checks the result and replaces
   `s3://<lake>/gold/commerce/daily_sales`. Our order is now part of one row.
5. Each job prints one JSON result line and exits with 0 (ok), 1 (failed while running) or
   2 (invalid job), which is how Airflow knows what happened. A silver or gold job also keeps what each
   quality rule found in `s3://<lake>/quality/<layer>`
   ([how to query it](../airflow/README.md#quality-results)).
6. When silver is done, `check_columns` compares the columns that the jobs wrote with the
   [table definitions](../analytics/README.md) and reports those that nobody described. It stops nothing.

**CDC path**, continuously ([cdc/README.md](../cdc/README.md)):

1. Debezium, running in Kafka Connect, reads the same insert from PostgreSQL's write-ahead log
   (MySQL: the binlog) and publishes it to the Kafka topic
   `cdc.sales.commerce_pg.sales.orders`.
2. The [cdc-applier](../cdc/README.md) merges it into the Delta table
   `s3://<lake>/silver/sales/orders`, and can keep the raw change in `bronze/cdc/`. It stores the
   Kafka offset in the same Delta commit, so a crash neither loses nor repeats a change
   ([design](../cdc/docs/design.md)).

The two paths write to different folders on purpose: `silver/commerce/...` for batch,
`silver/sales/...` and `silver/operations/...` for CDC. They never share a table. Gold reads only
the batch tables, so it does not need CDC.

## Find and trust the data

Five parts read what the pipelines leave behind. None of them moves data:

- **Table descriptions**, [analytics/tables](../analytics/README.md): what each batch silver and gold table and its columns
  mean, who owns it and which columns are personal. Trino, Metabase and the portal read these files.
- **Lineage**, [lineage/](../lineage/README.md): a command line tool that follows a column or a row back to the source, and says
  which tables and dashboards use a column.
- **The data portal**, [portal/](../portal/README.md): pages where people find a table with its meaning, checks, last run and
  lineage. It only reads, and runs on a laptop.
- **Numbers for applications**, [api/](../api/README.md): a program that answers with the numbers of the portal and the dashboard, one
  file per API. It has no keys yet, so it runs only on a laptop and for nobody else.
- **Checks on finished tables**, [quality/](../quality/README.md): dbt tests that count wrong rows. Each night on the eight live
  tables; the results are stored, and the portal shows them.

## Where state lives

| What | Where | If you lose it |
|---|---|---|
| Data | the lake: S3 bucket, or MinIO on kind | batch tables can be rebuilt from the source; CDC tables by a new snapshot ([runbook](../cdc/docs/runbook.md)) |
| CDC progress | inside each Delta table, next to the data | nothing extra to restore |
| Airflow history, Metabase dashboards | their PostgreSQL databases (RDS on AWS) | runs and dashboards are gone, data is not |
| Infrastructure | Terraform state in S3 (`terraform/envs/bootstrap`) | see [terraform/README.md](../terraform/README.md) |
| Secrets | AWS Secrets Manager; development values in the local charts | never in Git |

## Environments

| | Laptop | AWS |
|---|---|---|
| Kubernetes | kind | EKS |
| Lake | MinIO (community build) | S3 |
| Databases | PostgreSQL and MySQL pods | RDS |
| Kafka | Strimzi in the cluster | Strimzi, or MSK (no IAM login yet) |
| Images | `kind load` | ECR |
| Installed with | `helm` or `terraform/envs/local` | `terraform/envs/aws-dev`, `aws-prod` |

## From a change to production

Pull request → CI tests only the affected components ([components.toml](../ci/components.toml))
→ merge to `main` → images are built, scanned, tested, published and signed → deploy to aws-dev →
approval → aws-prod. Details: [ci/README.md](../ci/README.md).

## What does not exist yet

- **No query engine on AWS.** On a laptop an optional [Trino pod](../k8s/charts/trino/README.md) answers SQL on the gold
  tables, and Metabase shows a [dashboard](../analytics/README.md#dashboards) on them. On AWS Metabase reads only the
  source databases.
- **Nobody is notified yet.** The optional [observability chart](../k8s/charts/observability/README.md) has alerts
  and dashboards, tested on kind in CI ([e2e/observability](../e2e/observability/README.md)), but no address to
  send them to.
- **The data portal takes no requests.** Its forms show sample data. With a
  sign-in and a database roles decide who sees which table; it listens on this computer only ([what comes next](detailed-todo/portal-connections.md)).
- **No AWS deployment has been made.** The Terraform code is tested with mocks and on kind.

What comes next is in [ROADMAP.md](ROADMAP.md); open points of what exists are in
[CHECKLIST.md](CHECKLIST.md#open-points).

## Glossary

| Term | Meaning here |
|---|---|
| applier | `cdc-applier`: reads change topics from Kafka and merges them into Delta tables |
| CDC | change data capture: copying each change from the database log instead of querying tables |
| component | a folder with its own Makefile, README and AGENTS.md, listed in `ci/components.toml` |
| conformance | the suite that runs the same silver jobs on all three engines and compares the results |
| contract | a document that several components rely on; it changes together with all of them |
| Delta | table format on top of Parquet with atomic commits, used for CDC tables |
| domain | a business area; a folder in `airflow/dags/domains/` and a prefix in DAG names |
| engine | one implementation of a job spec: DuckDB, Spark or Rust |
| gold table | a small table of totals, rebuilt from silver by one SQL query |
| grain | what one row of a table stands for, e.g. one day, currency, channel and country |
| job | one JSON or YAML file that says what to read, do and write; an engine runs it |
| lake | the S3 bucket (or MinIO) with one folder per layer |
| processor | a container image that runs jobs for one layer and engine, e.g. `duckdb-silver` |
| quarantine | where silver puts rejected rows, with the reason |
| record hash | `_record_hash`: fingerprint of a silver row, equal on every engine |
