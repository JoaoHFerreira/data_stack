# Kubernetes runtime contract (v1)

The stable interface between **pipelines** (`airflow/dags/domains/**.yaml`), the **Helm
charts** (`k8s/charts/`) and **Terraform** (`terraform/`). Every name below is identical in
every environment (kind locally, EKS in AWS), so a pipeline never changes between them.
Only the *values* behind the names differ (bucket name, endpoint, role ARNs, DB hosts).

> Changing any name in this file is a breaking change: update this file, the charts, their
> unit tests, Terraform and every pipeline that uses the name **in the same change**.

Contents: [Namespaces](#1-namespaces) · [Service accounts and IRSA](#2-service-accounts-and-irsa)
· [RBAC](#3-rbac) · [Lake](#4-lake-configmap-lake-config-and-secret-lake-s3-credentials)
· [Databases](#5-source-databases) · [Kafka / CDC](#6-kafka-and-cdc) · [Airflow](#7-airflow)
· [Images](#8-images) · [Labels](#9-labels-and-annotations) · [Who creates what](#10-who-creates-what)
· [Example pipeline task](#11-example-pipeline-task) · [Terraform checklist](#12-terraform-checklist)
· [Metrics](#13-metrics)

## 1. Namespaces

Created by the `pipeline-runtime` chart (never by the component charts, which only install
into them). Terraform must install `pipeline-runtime` first.

| Namespace | Holds | local (kind) | aws (EKS) | Pod Security (enforce / warn) |
|-----------|-------|:---:|:---:|---|
| `airflow` | Airflow scheduler, api-server/webserver, triggerer, dag-processor, task worker pods, metadata DB (local) | yes | yes | `baseline` / `restricted` |
| `data-pipelines` | processor pods started by Airflow (`kubernetes_pod`), `processor-job` runs | yes | yes | `baseline` / `restricted` |
| `cdc` | Strimzi operator, Kafka (KRaft), Kafka Connect + Debezium, cdc-applier | yes | yes | `baseline` / `restricted` |
| `sources` | OLTP databases (Postgres `commerce`, MySQL `operations`) and the simulator | yes (StatefulSets) | yes (ExternalName → RDS; simulator jobs only) | `baseline` / `restricted` |
| `lake` | MinIO (the S3 lake) | yes | **no** (S3) | `baseline` / `restricted` |
| `bi` | Metabase (+ its application DB locally); Trino when it is installed (local only) | yes | yes | `baseline` / `restricted` |
| `observability` | Prometheus, Alertmanager, Grafana (chart `observability`); its two database exporters run in `airflow` and `cdc`, next to the Secrets they read | yes | yes | `baseline` / `restricted` |

`baseline` is enforced (not `restricted`): the DAG factory now gives every
`kubernetes_pod` task a restricted-compliant security context by default (opt-out
`security_context: {}`), but pipelines that opt out (e.g. an image that runs as root) still need
`baseline`; every pod of *our* charts is
already `restricted`-compliant (see `k8s/README.md`, Security model).

## 2. Service accounts and IRSA

Created by `pipeline-runtime` (rows marked **rt**) or by the component chart (rows marked
**chart**). In AWS each one that touches AWS gets an IAM role through IRSA:

```yaml
metadata:
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::<account>:role/<name_prefix>-<role key>
    eks.amazonaws.com/sts-regional-endpoints: "true"
```

The role key is the service account name (e.g. `data-stack-dev-bronze-runner`).
The charts never build the ARN: Terraform passes the full ARN in values
(`serviceAccounts.<name>.roleArn` in `pipeline-runtime`, `serviceAccount.roleArn` in the
component charts, `airflow.irsaRoleArn` in the airflow chart). Empty ARN → no annotation (local).

| Namespace | Service account | By | Used by | AWS permissions (IRSA policy) |
|-----------|-----------------|----|---------|-------------------------------|
| `data-pipelines` | `bronze-runner` | rt | bronze processors (`*-bronze`) | S3 `GetObject/PutObject/DeleteObject` on `raw/*`, `bronze/*`; `Get/PutObject` on `_runs/bronze/*` (run records); `ListBucket` on the lake bucket |
| `data-pipelines` | `silver-runner` | rt | silver processors (`*-silver`), the column check (section 7), and the checks on live tables (`quality-checks`) | S3 `GetObject` on `bronze/*` and `_runs/bronze/*`; `Get/Put/DeleteObject` on `silver/*`, `quarantine/*` and `quality/*`; `Get/PutObject` on `_runs/silver/*` (run records); `ListBucket` |
| `data-pipelines` | `gold-runner` | rt | gold processor (`duckdb-gold`) | S3 `GetObject` on `silver/*`; `Get/Put/DeleteObject` on `gold/*`; `Get/PutObject` on `quality/gold/*` (what its rules found); `ListBucket` |
| `cdc` | `cdc-applier` | rt | cdc-applier Deployment / CronJob | S3 `Get/Put/DeleteObject` on `silver/*` and `_cdc/*` (checkpoints); `Put/DeleteObject` on `bronze/cdc/*` (change log, the `changelog` of each job spec); `ListBucket` |
| `cdc` | `cdc-connect` | Strimzi | Kafka Connect pods (created by the operator from the `KafkaConnect` named `cdc`) | none, or `kafka-cluster:*` on the MSK cluster when MSK IAM auth is used |
| `sources` | `oltp-simulator` | rt | seed Job, db-bootstrap Job, workload Deployment | none |
| `bi` | `metabase` | rt | Metabase | none (optional: `GetObject` on `gold/*` for Athena/S3 drivers) |
| `bi` | `trino` | chart (local only) | Trino: SQL on gold, and on silver without personal columns, never on the live tables | — |
| `bi` | `catalog-register` | chart (local only) | the Job that registers the tables in Trino | — |
| `lake` | `minio` | chart (local only) | MinIO | — |
| `airflow` | `airflow-scheduler`, `airflow-worker`, `airflow-triggerer`, `airflow-webserver` (Airflow 2) / `airflow-api-server` (Airflow 3), `airflow-dag-processor` | airflow chart (names pinned in values) | Airflow | one role `<name_prefix>-airflow`: S3 `Get/PutObject` on `airflow-logs/*` of the logs bucket (default: the lake bucket), `ListBucket` |

Processor service accounts have `automountServiceAccountToken: false` (they never call the
Kubernetes API; the EKS webhook still injects the web-identity token). A task picks its
account with `service_account_name: bronze-runner` (KubernetesPodOperator argument).

IRSA trust policy subject: `system:serviceaccount:<namespace>:<service account>`,
audience `sts.amazonaws.com`.

## 3. RBAC

`pipeline-runtime` creates, in each namespace of `rbac.namespaces` (default `data-pipelines` and `cdc`, so the CDC applier DAGs can launch pods):

- `Role/airflow-pod-launcher`:
  `pods` (create, get, list, watch, delete, patch), `pods/log` (get, list, watch),
  `pods/exec` (create, get; XCom sidecar), `events` (get, list, watch),
  `configmaps`/`secrets` none, `persistentvolumeclaims` (get, list).
- `RoleBinding/airflow-pod-launcher` → subjects: service accounts `airflow-worker`,
  `airflow-triggerer`, `airflow-scheduler` in namespace `airflow` (list overridable:
  `rbac.airflowServiceAccounts`).

With the KubernetesExecutor the KubernetesPodOperator runs inside a task pod using
`airflow-worker`; in deferrable mode the triggerer (`airflow-triggerer`) watches the pod.

## 4. Lake: ConfigMap `lake-config` and Secret `lake-s3-credentials`

Created by `pipeline-runtime` in every namespace of `lake.namespaces`
(default `data-pipelines`, `cdc`, `bi`). Keys are environment-variable names, so a task
loads them with `env_from` and the standard SDK variables just work.

### ConfigMap `lake-config`

| Key | local (kind + MinIO) | aws | Meaning |
|-----|----------------------|-----|---------|
| `DATA_STACK_ENV` | `local` | `dev` / `prod` | informative only (logs, metrics); never branch on it |
| `LAKE_BUCKET` | `lake` | `<name_prefix>-lake-<hash>` (Terraform adds a short hash so the name is globally unique; read it from Terraform output `lake_bucket`) | the lake bucket |
| `LAKE_RAW_URI` | `s3://lake/raw` | `s3://<bucket>/raw` | landing files |
| `LAKE_BRONZE_URI` | `s3://lake/bronze` | `s3://<bucket>/bronze` | bronze layer (Parquet) |
| `LAKE_SILVER_URI` | `s3://lake/silver` | `s3://<bucket>/silver` | silver layer: Parquet from the batch jobs, Delta from CDC |
| `LAKE_GOLD_URI` | `s3://lake/gold` | `s3://<bucket>/gold` | gold layer (Parquet, one file per table) |
| `LAKE_QUARANTINE_URI` | `s3://lake/quarantine` | `s3://<bucket>/quarantine` | silver rows rejected by quality rules (30-day expiry) |
| `LAKE_QUALITY_URI` | `s3://lake/quality` | `s3://<bucket>/quality` | what the quality rules of each run found (`silver/`, `gold/`, and `live/` for the live tables; the same columns: see [Stored results](../processors/SILVER_JOB_SPEC.md#stored-results)), and the columns that nobody described (`columns/`: see [the report](../analytics/README.md#the-report)); never expires |
| `LAKE_CDC_CHECKPOINT_URI` | `s3://lake/_cdc` | `s3://<bucket>/_cdc` | CDC applier state |
| `AWS_REGION` / `AWS_DEFAULT_REGION` | `us-east-1` | the region | |
| `AWS_ENDPOINT_URL_S3` | `http://minio.lake.svc.cluster.local:9000` | *key absent* | S3 endpoint (SDKs honour it) |
| `AWS_ENDPOINT_URL` | same as above | *key absent* | object_store / delta-rs |
| `AWS_ALLOW_HTTP` | `true` | `false` | object_store / delta-rs / the Rust processors |
| `LAKE_S3_URL_STYLE` | `path` | `vhost` | DuckDB `s3_url_style`; Spark `fs.s3a.path.style.access=true` when `path` |

Keys with an empty value are **omitted** (an empty `AWS_ENDPOINT_URL` breaks some SDKs).
Layer prefixes are fixed: `raw`, `bronze`, `silver`, `gold`, `_cdc`. `_runs/<layer>/...` holds the run
records of the job specs (`run_log`): it has no key here, a pipeline builds it from `LAKE_BUCKET`. The prefix `_catalog`
holds Trino's list of tables (local only): Trino writes it, nothing else reads it, and it is made again from Git.
**A table name in SQL** is `<layer>_<domain>.<table>` for the folder `<layer>/<domain>/<table>`: `gold/commerce/daily_sales`
is `gold_commerce.daily_sales`. **User names in Trino** (local only, no password): `catalog-register` changes the list of
tables, `portal` reads gold and silver with limits, any other name reads. A layer may live in
another bucket by setting its URI (`lake.layers.<layer>.uri` in values); IAM policies then
follow the URI.

### Secret `minio-reader` (local only)

Keys `accessKey`, `secretKey`, in namespace `lake`, from the `minio` chart. A MinIO user with the policy
`read-only-<bucket>` ([files/read-only-policy.json](charts/minio/files/read-only-policy.json)) for tools that
only read the lake, such as the data portal: it lists the bucket and gets objects below `bronze/`, `silver/`, `gold/`,
`quality/` and `_runs/silver/` (run records of the silver jobs). Pipelines do not use it.

### Secret `lake-s3-credentials` (local only)

Keys `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`. Created locally (MinIO keys) by
`pipeline-runtime` in the same namespaces; **does not exist in AWS** (IRSA). Therefore every
reference to it is `optional: true`:

```yaml
env_from:
  - {config_map: lake-config}
  - {secret: lake-s3-credentials, optional: true}
```

## 5. Source databases

Stable in-cluster DNS names, the same everywhere. Locally they are Services in front of
the `oltp-simulator` StatefulSets; in AWS the `oltp-simulator` chart renders them as
`ExternalName` Services pointing at the RDS endpoints Terraform passes in.

| Source | DNS name (port) | Database | Engine |
|--------|-----------------|----------|--------|
| commerce | `commerce-postgres.sources.svc.cluster.local` (5432) | `commerce` | PostgreSQL 16, `wal_level=logical` (RDS: `rds.logical_replication=1`) |
| operations | `operations-mysql.sources.svc.cluster.local` (3306) | `operations` | MySQL 8.0, `binlog_format=ROW`, `binlog_row_image=FULL`, `gtid_mode=ON`, `enforce_gtid_consistency=ON` |

**ConfigMap `db-<source>`** (`db-commerce`, `db-operations`) in `data-pipelines`, `cdc`,
`sources`, `bi`: keys `DB_TYPE` (`postgres`/`mysql`), `DB_HOST`, `DB_PORT`, `DB_NAME`,
`DB_SSL_MODE`. Load several with a prefix: `{config_map: db-commerce, prefix: COMMERCE_}`.

**Secret `db-<source>-<user>`**, keys `username`, `password`; `<user>` uses dashes:

| Secret | DB user | Namespaces | Privileges |
|--------|---------|-----------|------------|
| `db-commerce-oltp`, `db-operations-oltp` | `oltp` | `sources` | owner of the schemas (simulator) |
| `db-commerce-bronze-reader`, `db-operations-bronze-reader` | `bronze_reader` | `data-pipelines`, `bi`, `sources` | `SELECT` on the source schemas |
| `db-commerce-debezium`, `db-operations-debezium` | `debezium` | `cdc`, `sources` | Postgres: `REPLICATION` (RDS: `rds_replication`) + `SELECT`; MySQL: `SELECT, RELOAD, SHOW DATABASES, REPLICATION SLAVE, REPLICATION CLIENT, LOCK TABLES` |
| `db-commerce-catalog-reader`, `db-operations-catalog-reader` | `catalog_reader` | `sources` | names and types of tables and columns, no row: Postgres `CONNECT`, MySQL `REFERENCES`. For the data portal, which does not run in the cluster yet. Optional: without the Secret the user is not created |
| `db-commerce-admin`, `db-operations-admin` | `postgres` / `root` (RDS master) | `sources` | used only by the `oltp-db-bootstrap-*` Jobs that create the users above (the `sources` copies of the other Secrets give them the passwords) |

Locally the `oltp-simulator` chart creates all of them (development passwords); in AWS
Terraform creates them (`kubernetes_secret`, from RDS / Secrets Manager) except
`db-*-catalog-reader`, and the chart is
installed with `credentials.create=false`.

## 6. Kafka and CDC

| Name | Value |
|------|-------|
| Kafka cluster (Strimzi `Kafka`) | `cdc` in namespace `cdc`, KRaft, `KafkaNodePool` `dual` (local) or `controller` + `broker` (aws) |
| Bootstrap | `cdc-kafka-bootstrap.cdc.svc.cluster.local:9092` (plain, in-cluster) / `:9093` (TLS) |
| Kafka Connect (Strimzi `KafkaConnect`) | `cdc` (pods use service account `cdc-connect`) → REST `http://cdc-connect-api.cdc.svc.cluster.local:8083` |
| ConfigMap `kafka-config` (namespaces `cdc`, `data-pipelines`) | `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_SECURITY_PROTOCOL`, `CONNECT_URL`; with MSK the chart writes the MSK brokers here |
| Topics | `cdc.<domain>.<source>.<schema>.<table>` (Debezium `topic.prefix` = `cdc.<domain>.<source>`), schema history `_cdc-schema-history.<domain>.<source>`, Connect internals `_cdc-connect-{configs,offsets,status}` |
| Connector names | `cdc-<domain>-<source>` from `cdc/connectors/templates`; the KafkaConnector resource (= Connect connector name) replaces `_` by `-` |
| Connector DB passwords | env `CDC_PG_PASSWORD` / `CDC_MYSQL_PASSWORD` in the Connect pods, from `db-commerce-debezium` / `db-operations-debezium` (`${env:...}` config provider) |

## 7. Airflow

| Item | Value |
|------|-------|
| Namespace / release | `airflow` / `airflow` |
| `AIRFLOW_CONN_KUBERNETES_DEFAULT` | `{"conn_type": "kubernetes", "extra": {"in_cluster": true, "namespace": "data-pipelines"}}` |
| `DAG_FACTORY_IMAGE_REGISTRY` | empty locally (images loaded with `kind load`), `<account>.dkr.ecr.<region>.amazonaws.com/<name_prefix>` in AWS |
| Airflow Variables (env `AIRFLOW_VAR_*`) | `data_stack_env`, `lake_bucket`, `lake_raw_uri`, `lake_bronze_uri`, `lake_silver_uri`, `lake_gold_uri`, `lake_quarantine_uri`, `lake_quality_uri` — same values as `lake-config`, for Jinja in job arguments: `{{ var.value.lake_bronze_uri }}` |
| ConfigMap `column-check` (namespace `data-pipelines`, by `pipeline-runtime`) | `check_columns.py` and `tables.json`, made from [analytics/](../analytics/README.md#columns-that-nobody-described): a pipeline mounts it and runs the script in the image `duckdb-silver` |
| DAGs | git-sync of this repository, sub-path `airflow/dags` (or a baked image) |
| Remote logs | `s3://<logs bucket>/airflow-logs` (connection `aws_logs`: IRSA in AWS, MinIO keys locally) |
| User of the data portal | Secret `airflow-portal-reader` (`username`, `password`): it reads DAGs, runs and tasks over `/api/v1` with a password, and nothing else. Only with `portalReader.enabled` (local); then the API takes the password of every Airflow user ([why](charts/airflow/README.md#the-user-of-the-data-portal)) |

## 8. Images

Reference: `<registry>/<image>:<tag>`, or `<image>:<tag>` when the registry is empty
(kind + `kind load docker-image`). Image names are fixed per component
(`docs/component-contract.md`): `duckdb-bronze`, `duckdb-silver`, `spark-bronze`,
`spark-silver`, `rust-bronze`, `rust-silver`, `duckdb-gold`, `quality-checks`, `cdc-applier`, `cdc-connect`
(outside Kubernetes), `cdc-connect-strimzi` (Kafka Connect in Kubernetes), `oltp-simulator`. In AWS the registry is the ECR prefix
`<account>.dkr.ecr.<region>.amazonaws.com/<name_prefix>`, one ECR repository per image name.
Every chart takes `global.imageRegistry` (same value as `DAG_FACTORY_IMAGE_REGISTRY`) and
`image.tag` (`connect.image.tag` in the `kafka` chart); pipelines name images without a registry (`duckdb-bronze:1.0.0`).
CI publishes exactly these names: a test in `ci/` compares this list, `ci/components.toml`, the charts and Terraform.

## 9. Labels and annotations

On every object our charts create:

| Label | Value |
|-------|-------|
| `app.kubernetes.io/name` | component (`cdc-applier`, `minio`, ...) |
| `app.kubernetes.io/instance` | Helm release |
| `app.kubernetes.io/version` | chart appVersion |
| `app.kubernetes.io/component` | role inside the chart (`workload`, `seed`, `database`, ...) |
| `app.kubernetes.io/part-of` | `data-stack` |
| `app.kubernetes.io/managed-by` | `Helm` |
| `helm.sh/chart` | `<chart>-<version>` |
| `data-stack.io/layer` | `bronze` / `silver` / `gold` / `cdc` / `source` / `lake` / `bi` / `orchestration` / `platform` |
| `data-stack.io/env` | `local` / `dev` / `prod` (namespaces and pipeline-runtime objects) |

Processor pods should carry `data-stack.io/layer`, `data-stack.io/domain` and
`data-stack.io/pipeline` (task `labels:`); NetworkPolicies in `data-pipelines` select
on `data-stack.io/layer`. Namespaces carry `data-stack.io/namespace-role`
(`orchestration`, `compute`, `cdc`, `sources`, `lake`, `bi`, `observability`) and
`kubernetes.io/metadata.name` (set by Kubernetes); NetworkPolicies select namespaces by the
latter.

## 10. Who creates what

| Object | local | aws |
|--------|-------|-----|
| Namespaces, SAs, RBAC, `lake-config`, quotas | `pipeline-runtime` (values-local) | `pipeline-runtime` (values-aws + role ARNs from Terraform) |
| `lake-s3-credentials` | `pipeline-runtime` (MinIO keys) | — (absent) |
| Lake bucket | `minio` chart (bucket Job) | Terraform (S3) |
| `db-*` ConfigMaps + Services | `oltp-simulator` chart | `oltp-simulator` chart (`external` hosts from Terraform) |
| `db-*` Secrets | `oltp-simulator` chart | Terraform |
| Databases | `oltp-simulator` StatefulSets | Terraform (RDS) |
| Secret `metabase-admin` (keys `email`, `password`), connection and dashboards on gold (optional) | `metabase` chart with `gold.enabled`, from `analytics/dashboards` | — |
| Trino and its tables (optional) | `trino` chart, from the definitions in `analytics/tables` | — |
| Kafka | `kafka` chart (Strimzi) | `kafka` chart, or MSK (Terraform) + `kafka.external` |
| ECR repositories, IAM roles | — | Terraform |
| Prometheus, Alertmanager, Grafana, exporters, alert rules | `observability` chart | `observability` chart |
| `airflow-portal-reader` Secret and user (optional) | `airflow` chart | off; by hand when somebody switches it on |
| Secret with the Alertmanager receiver (optional) | by hand | by hand |

## 11. Example pipeline task

```yaml
# airflow/dags/domains/sales/orders.yaml — identical in local and aws
description: Orders from the commerce database to bronze, then silver
schedule: "@hourly"
tasks:
  - task_id: extract_orders
    operator: kubernetes_pod
    image: duckdb-bronze:1.0.0                 # registry from DAG_FACTORY_IMAGE_REGISTRY
    service_account_name: bronze-runner        # IRSA role in AWS
    labels: {data-stack.io/layer: bronze, data-stack.io/domain: sales, data-stack.io/pipeline: orders}
    arguments:
      - --job-json
      - >-
        {"version": 1,
         "source": {"type": "postgres", "host": "commerce-postgres.sources.svc.cluster.local",
                    "database": "commerce", "user": "bronze_reader",
                    "password_env": "SOURCE_DB_PASSWORD", "table": "sales.orders"},
         "target": {"path": "{{ var.value.lake_bronze_uri }}/sales/orders"}}
    env_from:
      - {config_map: lake-config}
      - {secret: lake-s3-credentials, optional: true}   # MinIO keys locally, absent in AWS
    secrets:
      - {secret: db-commerce-bronze-reader, key: password, env: SOURCE_DB_PASSWORD}
    resources:
      requests: {cpu: 250m, memory: 512Mi}
      limits: {cpu: "1", memory: 1Gi}
    execution_timeout: 30m

  - task_id: curate_orders
    operator: kubernetes_pod
    image: duckdb-silver:1.0.0
    service_account_name: silver-runner
    labels: {data-stack.io/layer: silver, data-stack.io/domain: sales, data-stack.io/pipeline: orders}
    arguments: ["--job", "/jobs/sales/orders_silver.yaml"]
    env_from:
      - {config_map: lake-config}
      - {secret: lake-s3-credentials, optional: true}
    upstream: extract_orders
```

The S3 endpoint, region and `allow_http` are deliberately absent from the job: processors
take them from `lake-config` (`AWS_ENDPOINT_URL_S3`, `AWS_REGION`, `AWS_ALLOW_HTTP`) when
the job's `target.s3` omits them.

## 12. Terraform checklist

1. Install order (each a `helm_release` with `chart = "${path.module}/../../k8s/charts/<chart>"`):
   `pipeline-runtime` → `minio` (local) → `oltp-simulator` → `kafka` → `cdc-applier` →
   `airflow` → `trino` (local, optional) → `metabase` → `observability`. Run `make -C k8s deps` (or `helm dependency build`)
   before `airflow`, `kafka` and `observability`, which have upstream dependencies.
2. Values files: `values-local.yaml` (kind) or `values-aws.yaml`, plus Terraform-computed
   values (`yamlencode`): role ARNs, bucket, region, ECR registry, RDS hosts, MSK brokers.
3. IAM roles named `<name_prefix>-<service account>` with the policies of section 2, trust on
   the EKS OIDC provider for `system:serviceaccount:<ns>:<sa>`.
4. `db-*` Secrets (section 5) in AWS, before `oltp-simulator` / `kafka` / pipelines run.
5. RDS parameter groups: Postgres `rds.logical_replication=1`; MySQL `binlog_format=ROW`,
   `binlog_row_image=FULL`, `gtid-mode=ON`, `enforce_gtid_consistency=ON`, binlog retention
   ≥ 24 h (`mysql.rds_set_configuration`).
6. kind: one control-plane node runs everything (`kind/cluster.yaml`); our images are loaded with
   `kind load`, no registry is needed; see
   `k8s/README.md` (Quickstart on kind).

## 13. Metrics

Read by the Prometheus of the `observability` chart. Off by default in the charts that serve them.

| Source | Namespace | Port (name) | Served when | Metrics |
|--------|-----------|-------------|-------------|---------|
| `cdc-applier` (continuous Deployments) | `cdc` | 9108 (`metrics`) | `metrics.enabled` in `cdc-applier` | `cdc_applier_lag_seconds`, `cdc_applier_lag_messages`, `cdc_applier_messages_applied_total` ([CDC_SPEC.md](../cdc/CDC_SPEC.md#1-invocation)) |
| Kafka Connect | `cdc` | 9404 (`tcp-prometheus`, set by Strimzi) | `connect.metrics.enabled` in `kafka` | `kafka_connect_connector_task_running`, `debezium_connected`, `debezium_snapshot_running`, `debezium_seconds_behind_source`, `debezium_seconds_since_last_event`, `debezium_events_seen_total` |
| `airflow-exporter` | `airflow` | 9399 (`metrics`) | `pipelines.enabled` in `observability` | `airflow_dag_last_run_failed`, `airflow_dag_overdue_seconds`, `airflow_dag_unused_tables_seconds`, `airflow_dag_last_success_timestamp_seconds`, `airflow_dag_last_run_duration_seconds` |
| `replication-slot-exporter` | `cdc` | 9399 (`metrics`) | `cdc.enabled` in `observability` | `postgres_replication_slot_retained_bytes`, `postgres_replication_slot_active` |

Services in `observability`: `observability-prometheus:9090`, `observability-alertmanager:9093`,
`grafana:80` (password of `admin` in Secret `grafana`, key `admin-password`).
