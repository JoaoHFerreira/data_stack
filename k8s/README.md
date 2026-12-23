# k8s/ — Kubernetes layer of the data stack (Helm charts)

Infrastructure as code for everything that runs *in* the cluster: namespaces, identities,
the lake configuration, Airflow, Kafka + Debezium, the CDC applier, the OLTP sources,
MinIO, Metabase and, when switched on, Trino and the monitoring of all this. Terraform (`terraform/`) installs these charts with `helm_release`
from their local paths; developers install them on kind with the same commands.

The interface between pipelines, charts and Terraform is
**[RUNTIME_CONTRACT.md](RUNTIME_CONTRACT.md)**: names that never change between local
and AWS, so a pipeline YAML runs unchanged in both.

Contents: [Architecture](#architecture) · [Charts](#charts) · [Install order](#install-order)
· [Quickstart on kind](#quickstart-on-kind) · [Values reference](#values-reference)
· [Pipelines and the runtime contract](#how-pipelines-use-the-runtime-contract)
· [Security model](#security-model) · [Testing](#testing) · [Upgrades](#upgrades)
· [Troubleshooting](#troubleshooting)

## Architecture

```mermaid
flowchart LR
  subgraph airflow["ns airflow (chart airflow)"]
    SCH[scheduler / triggerer<br/>webserver]
    WK[task pods<br/>KubernetesExecutor]
  end
  subgraph dp["ns data-pipelines (pipeline-runtime)"]
    BR[bronze pods<br/>sa bronze-runner]
    SR[silver pods<br/>sa silver-runner]
    GR[gold pods<br/>sa gold-runner]
  end
  subgraph cdc["ns cdc (charts kafka, cdc-applier)"]
    OP[Strimzi operator]
    K[(Kafka cdc<br/>KRaft)]
    KC[Kafka Connect cdc<br/>Debezium PG + MySQL]
    AP[cdc-applier]
  end
  subgraph src["ns sources (oltp-simulator)"]
    PG[(commerce-postgres)]
    MY[(operations-mysql)]
    SIM[seed Job + workload]
  end
  subgraph lake["ns lake (minio, local only)"]
    S3[(MinIO lake)]
  end
  subgraph bi["ns bi (metabase, trino)"]
    MB[Metabase]
    TR[Trino<br/>local only, optional]
  end
  subgraph obs["ns observability (observability, optional)"]
    PR[Prometheus] --> AM[Alertmanager]
    PR --> GF[Grafana]
  end
  SCH --> WK -->|kubernetes_pod| BR & SR & GR
  BR -->|SELECT| PG & MY
  BR & SR & GR -->|Parquet| S3
  SIM --> PG & MY
  PG & MY -->|WAL / binlog| KC --> K --> AP -->|Delta silver| S3
  OP -.manages.-> K & KC
  MB --> PG & MY
  MB -.->|optional| TR
  TR -->|SELECT on gold| S3
  PR -.metrics.-> SCH & KC & AP & PG
```

| | local (kind) | AWS (EKS) |
|---|---|---|
| Lake | MinIO (`minio` chart, ns `lake`), keys in `lake-s3-credentials` | S3 bucket (Terraform), IRSA, no keys |
| SQL on gold | Trino (`trino` chart, optional) | does not exist yet: [design](../docs/detailed-todo/query-engine.md) |
| Source DBs | StatefulSets in `sources` | RDS; `ExternalName` Services with the same DNS names |
| Kafka | Strimzi, 1 dual-role node | Strimzi 3+3 nodes, or MSK (`external.enabled`) |
| Images | `kind load docker-image`, empty registry | ECR prefix in `global.imageRegistry` / `DAG_FACTORY_IMAGE_REGISTRY` |
| Airflow DAGs | repository mounted into kind (`localDags`) | git-sync (or baked image) |
| Airflow / Metabase DB | Postgres StatefulSets | RDS (Secrets from Terraform) |

## Charts

| Chart | Namespace | Deploys | Local | AWS |
|-------|-----------|---------|:---:|:---:|
| [`common`](charts/common) | — | library: labels, image refs, security contexts, IRSA annotations | | |
| [`pipeline-runtime`](charts/pipeline-runtime) | many | namespaces, service accounts (IRSA), RBAC for Airflow, `lake-config`, `lake-s3-credentials`, ResourceQuota/LimitRange, default-deny NetworkPolicies | yes | yes |
| [`minio`](charts/minio) | `lake` | MinIO + bucket Job | yes | no |
| [`oltp-simulator`](charts/oltp-simulator) | `sources` | Postgres 16 + MySQL 8 (CDC settings) or ExternalName → RDS, `db-*` ConfigMaps/Secrets, bootstrap Jobs (users), seed Job, workload | yes | yes |
| [`kafka`](charts/kafka) | `cdc` | Strimzi 1.4.0 operator, Kafka 4.4.0 (KRaft, KafkaNodePools), KafkaConnect + Debezium 3.8.0, KafkaConnectors rendered from `cdc/connectors`, KafkaTopics, `kafka-config` | yes | yes |
| [`cdc-applier`](charts/cdc-applier) | `cdc` | Deployment per job (continuous), CronJobs `--once` / `--maintenance` | yes | yes |
| [`airflow`](charts/airflow) | `airflow` | official apache-airflow chart 1.22.0 (Airflow 2.11.0, KubernetesExecutor) + contract glue | yes | yes |
| [`trino`](charts/trino) | `bi` | Trino, one pod, read-only on gold, and the Job that registers the tables of [analytics/](../analytics/README.md) | optional | no |
| [`metabase`](charts/metabase) | `bi` | Metabase + app DB (local) or external, Ingress, PDB; optional: a Job that publishes the dashboards on gold | yes | yes |
| [`observability`](charts/observability) | `observability` | Prometheus, Alertmanager and Grafana (kube-prometheus-stack, trimmed), SQL exporters, alerts, two dashboards | optional | yes |
| [`processor-job`](charts/processor-job) | `data-pipelines` | one-off Job running any processor image (dev convenience) | yes | yes |

Every chart has `values.yaml` (documented defaults), `values.schema.json` (unknown
top-level keys are rejected), `values-local.yaml`, `values-aws.yaml`, `NOTES.txt`,
`README.md`, `AGENTS.md` and `tests/` (helm-unittest).

## Install order

```
pipeline-runtime → minio (local) → oltp-simulator → kafka → cdc-applier → airflow → trino (local, optional) → metabase → observability (optional)
```

`pipeline-runtime` creates the namespaces (the other charts never do: no
`--create-namespace`); install it with any namespace (`default`).

| Release | Chart | Namespace | Helm flags |
|---------|-------|-----------|-----------|
| `runtime` | pipeline-runtime | `default` | `--wait` |
| `minio` | minio | `lake` | `--wait` |
| `oltp` | oltp-simulator | `sources` | **no `--wait`** (the bootstrap/seed hooks are the readiness gate; `--wait` would wait for the workload, which waits for the seed) |
| `kafka` | kafka | `cdc` | `--wait` (CRDs come from the Strimzi subchart's `crds/`) |
| `cdc-applier` | cdc-applier | `cdc` | `--wait` |
| `airflow` | airflow | `airflow` | `--wait --timeout 15m`; release name must be `airflow` (service names) |
| `trino` | trino | `bi` | `--wait` |
| `metabase` | metabase | `bi` | `--wait` |
| `observability` | observability | `observability` | `--wait`; first switch on the metrics of `kafka` and `cdc-applier` ([how](charts/observability/README.md#install)) |

Terraform: `helm_release` with `chart = "${path.module}/../../k8s/charts/<chart>"`,
`values = [file(".../values-<env>.yaml"), yamlencode(<computed>)]`, run `make -C k8s deps`
first (or `dependency_update = true` where the Helm repositories are reachable).

## Quickstart on kind

To see the platform work, use `make demo` ([docs/demo.md](../docs/demo.md)). The steps below are for working on
the charts, on a cluster that you control.

```bash
make -C k8s tools deps                       # pinned tools into k8s/.bin, chart dependencies
export PATH=$PWD/k8s/.bin:$PATH
sed "s#REPO_ROOT#$PWD#" k8s/kind/cluster.yaml > /tmp/kind.yaml
kind create cluster --config /tmp/kind.yaml   # cluster "data-stack", repo mounted at /data-stack

C=k8s/charts
helm install runtime $C/pipeline-runtime -f $C/pipeline-runtime/values-local.yaml --wait
helm install minio $C/minio -n lake -f $C/minio/values-local.yaml --wait
make -C oltp_simulator image && kind load docker-image oltp-simulator:dev --name data-stack
helm install oltp $C/oltp-simulator -n sources -f $C/oltp-simulator/values-local.yaml
e2e/cdc/scripts/install-cdc.sh             # kafka + cdc-applier with their images, waits until the connectors run (needs quay.io)
helm install airflow $C/airflow -n airflow -f $C/airflow/values-local.yaml --wait --timeout 15m
helm install trino $C/trino -n bi -f $C/trino/values-local.yaml --wait   # optional: SQL on gold, 1.5 GB more memory
helm install metabase $C/metabase -n bi -f $C/metabase/values-local.yaml    # with trino: --set gold.enabled=true

kubectl -n airflow port-forward svc/airflow-webserver 8080:8080    # Airflow UI
kubectl -n bi port-forward svc/metabase 3000:80                     # Metabase
kind delete cluster --name data-stack                               # when done
```

Kafka Connect on kind runs the image `cdc-connect-strimzi:dev` (`make -C cdc image-strimzi`,
[cdc/infra/README.md](../cdc/infra/README.md#the-cdc-connect-image)), loaded like the other images. Its base
and the operator come from quay.io. Strimzi's own build in the cluster (`connect.build`) would need a registry.

The smoke test (`make test-integration`) does the first three releases automatically and
checks them (see [Testing](#testing)).

## Values reference

Shared by every chart: `global.environment` (`local`/`dev`/`prod`, label `data-stack.io/env`),
`global.imageRegistry` (prefix of **our** images; images of Docker Hub have no `registry`
key), `global.imagePullSecrets`, `nameOverride`, `commonLabels`. An image is `registry`, `repository`, `tag`,
`pullPolicy` and optionally `digest`, which wins over the tag; an empty tag means the `appVersion` of the chart.
`podSecurityContext` and `securityContext` are added to the safe defaults of the library chart.

### pipeline-runtime

| Key | Default | Meaning |
|-----|---------|---------|
| `namespaces.items.<ns>.enabled` | all true (`lake` false in aws) | contract namespaces |
| `namespaces.keep` | `true` | `helm.sh/resource-policy: keep` on namespaces |
| `namespaces.podSecurity` | baseline / restricted / restricted | PSA enforce / warn / audit |
| `serviceAccounts.<name>.roleArn` | `""` | IRSA role (Terraform output); empty = no annotation |
| `rbac.airflowServiceAccounts` | worker, triggerer, scheduler | subjects of `airflow-pod-launcher` |
| `lake.bucket` / `region` / `endpoint` / `allowHttp` / `urlStyle` | `lake` / `us-east-1` / `""` / false / vhost | `lake-config` keys |
| `lake.layers.<layer>.uri` | `s3://<bucket>/<layer>` | per-layer override |
| `lake.credentials.create` | `false` (true locally) | `lake-s3-credentials` (MinIO keys) |
| `quota.hard`, `limitRange.*` | 8 CPU / 16Gi requests | data-pipelines quota and defaults |
| `networkPolicies.defaultDenyIngress` | data-pipelines, cdc, sources, lake, bi, observability | default-deny + same-namespace allow |

### oltp-simulator

| Key | Default | Meaning |
|-----|---------|---------|
| `postgres.enabled` / `mysql.enabled` | `true` | in-cluster DB; false → `ExternalName` to `*.external.host` |
| `postgres.external.flavor` | `rds` | `GRANT rds_replication` instead of `ALTER ROLE ... REPLICATION` |
| `postgres.parameters` | wal_level=logical, 10 slots/senders | server `-c` flags |
| `mysql.serverId`, `mysql.binlogExpireSeconds` | 1, 604800 | binlog settings (ROW/FULL/GTID always on) |
| `credentials.create` | `true` (false in aws) | `db-<source>-<user>` Secrets with dev passwords |
| `bootstrap.enabled` | `true` | hook Jobs creating `oltp`, `bronze_reader`, `debezium`, `catalog_reader`, signal/heartbeat tables |
| `seed.enabled`, `seed.args`, `seed.env` | true, `seed --apply-schema --if-empty` | seed hook Job |
| `workload.enabled`, `workload.env` | false (true local/aws) | `simulate` Deployment |
| `configMapNamespaces`, `consumerNamespaces` | see values.yaml | who gets the `db-<source>` ConfigMaps, and which user's Secret goes where |
| `networkPolicy.clientNamespaces` | data-pipelines, cdc, sources, bi | who may connect to the databases |
| `image.*` | `oltp-simulator`, tag = appVersion | our image |

### kafka

| Key | Default | Meaning |
|-----|---------|---------|
| `strimzi.enabled` | `true` | operator subchart (false if installed elsewhere) |
| `kafkaVersion` | `4.4.0` | Kafka and Connect version (Strimzi 1.4.0 supports 4.3.x, 4.4.0) |
| `kafka.nodePools` | `split` (local `dual`) | `controller` + `broker` pools or one dual-role pool |
| `kafka.replicas`, `kafka.storage`, `kafka.config` | 3, 20Gi, RF 3 / min ISR 2 | |
| `external.enabled` / `bootstrapServers` / `securityProtocol` | false, empty, `SSL` | MSK: no Kafka CRs, Connect + `kafka-config` use the given brokers |
| `kafka.clientNamespaces`, `kafkaConfig.namespaces` | cdc, data-pipelines | who may connect, and who gets the ConfigMap `kafka-config` |
| `connect.build.enabled` / `output.image` | true (local, aws: false) | Strimzi build of the Debezium plugins from Maven Central |
| `connect.image.{registry,repository,tag}` | none, `cdc-connect-strimzi`, none | the image when `connect.build` is off (local, aws): from `global.imageRegistry` like our other images. The tag is required; Terraform sets the deployed one |
| `connect.secretEnv` | `CDC_PG_PASSWORD`, `CDC_MYSQL_PASSWORD` | Secret refs exposed as env (`${env:...}`) |
| `connectors.items[]` | the two cdc instances | `instance` (file under `cdc/connectors/instances`), `vars`, `config` overrides |
| `topics[]` | `[]` | extra KafkaTopics |

### cdc-applier

| Key | Default | Meaning |
|-----|---------|---------|
| `jobs.<name>.spec` | sales-commerce, operations-mysql | job file (cdc/CDC_SPEC.md), mounted at `/jobs/<name>.yaml` |
| `jobs.<name>.continuous` | `true` | Deployment `cdc-applier-<name>` (1 replica, Recreate) |
| `jobs.<name>.once` / `maintenance` | off / nightly | CronJobs with `--once` / `--maintenance` |
| `serviceAccount.create` | `false` | uses `cdc-applier` from pipeline-runtime |
| `resources`, `maintenanceResources` | 250m/512Mi–1Gi, 2Gi | |
| `logLevel`, `extraEnv` | `INFO`, `{}` | environment of every applier pod |
| `terminationGracePeriodSeconds` | 60 | time to finish the batch that is being applied |
| `metrics.enabled` | `false` | port 9108 on the Deployments |

### airflow

| Key | Default | Meaning |
|-----|---------|---------|
| `runtime.imageRegistry` | `""` | `DAG_FACTORY_IMAGE_REGISTRY` |
| `runtime.imageTag` | `dev` | `AIRFLOW_VAR_DATA_STACK_IMAGE_TAG`: the tag of the images that the pipelines run |
| `runtime.extraEnv` | `{}` | more variables for every Airflow container |
| `runtime.podNamespace` | `data-pipelines` | `kubernetes_default` namespace |
| `runtime.lake.*` | bucket `lake` | `AIRFLOW_VAR_LAKE_*` |
| `runtime.logs.*` | `s3://<bucket>/airflow-logs` | remote logging; keys only locally |
| `metadataDb.enabled` | `true` (false in aws) | local Postgres → Secret `airflow-metadata` |
| `webserverSecret.create` | true (false in aws) | Secret `airflow-webserver-secret`, the same after an upgrade |
| `localDags.enabled` | false (true local) | hostPath PV of the repo's `airflow/dags` |
| `portalReader.*` | off (on locally) | user of the data portal, and passwords on the API: [read this first](charts/airflow/README.md#the-user-of-the-data-portal) |
| `airflow.*` | see values.yaml | values of the official chart |

### observability

| Key | Default | Meaning |
|-----|---------|---------|
| `pipelines.enabled`, `cdc.enabled` | `true` | exporters, alerts and dashboard of each part; false when it is not installed |
| `pipelines.lateAfterSeconds` | 7200 | a run this late alerts, and tables written this long ago that the waiting pipeline has not used |
| `cdc.applierJobs`, `cdc.connectors` | what the other charts install | each one alerts when it does not run |
| `cdc.behindAfterSeconds` | 300 | age of an unapplied change that alerts |
| `cdc.slot.*` | 1 GiB, 100 MiB per hour | size and growth of the replication slot that alert |
| `cdc.commerceDatabase.*` | contract names | the database that holds the slot |
| `kube-prometheus-stack.*` | see values.yaml | values of the upstream chart |

The metrics themselves: `connect.metrics.enabled` (kafka) and `metrics.enabled` (cdc-applier), both `false`.

### metabase / minio / trino / processor-job

See each chart's README: `appDb.local.enabled`, `appDb.external.existingSecret`,
`ingress.*`, `pdb.*`, `gold.*` (metabase); `buckets`, `auth.*`, `persistence.*` (minio); `resources`, `register.*` (trino); `image`,
`serviceAccountName`, `args`, `secrets`, `jobFile` (processor-job).

## How pipelines use the runtime contract

A `kubernetes_pod` task picks a service account, loads `lake-config` and the optional
`lake-s3-credentials`, reads DB passwords from `db-*` Secrets and refers to databases by
their contract DNS names. Example in [RUNTIME_CONTRACT.md §11](RUNTIME_CONTRACT.md#11-example-pipeline-task).
Airflow itself only orchestrates: it runs those pods in `data-pipelines` (RBAC from
`pipeline-runtime`), with the cluster and namespace from `AIRFLOW_CONN_KUBERNETES_DEFAULT`
and the registry from `DAG_FACTORY_IMAGE_REGISTRY` (both set by the airflow chart).

To run a processor by hand with the same contract:

```bash
helm install try $C/processor-job -n data-pipelines -f $C/processor-job/values-local.yaml \
  --set image.repository=duckdb-bronze --set-json 'args=["--job-json","{\"version\":1,...}"]' \
  --set-json 'secrets=[{"secret":"db-commerce-bronze-reader","key":"password","env":"SOURCE_DB_PASSWORD"}]'
kubectl -n data-pipelines logs -f job/try-processor-job
```

### Why KubernetesExecutor

Every task is a `KubernetesPodOperator` that only starts and watches a processor pod.
The KubernetesExecutor needs no broker (no Redis/ElastiCache to run), scales to zero
between runs and isolates each task in its own short-lived pod. (No autoscaler is installed yet: a burst waits for
room on the nodes.) The cost is one extra pod (~10 s start) per task; tasks can use
`deferrable: true` so the wait moves to the triggerer. CeleryExecutor stays available
(`airflow.executor: CeleryExecutor`, `airflow.redis.enabled: true`) for sub-second
latency needs. No processing library is installed in Airflow.

## Security model

- **Identities**: one service account per runtime role; in AWS each maps to an IAM role
  (IRSA) scoped to its lake prefixes (contract §2). Processor accounts never mount a
  Kubernetes token. No static cloud keys anywhere outside local MinIO.
- **RBAC**: Airflow may only manage pods (start, delete, exec, read logs and events) in `data-pipelines` and `cdc`
  (`rbac.namespaces` of pipeline-runtime).
- **Pod security**: namespaces enforce PSA `baseline` and warn/audit `restricted`; every pod
  of our charts is restricted-compliant (non-root, `RuntimeDefault` seccomp, no privilege
  escalation, all capabilities dropped, read-only root filesystem with `emptyDir` for
  `/tmp` and sockets; Metabase needs a writable root).
- **Network**: default-deny ingress in `data-pipelines`, `cdc`, `sources`, `lake`, `bi`, `observability` plus
  same-namespace allow; charts open only what is needed (DBs from pipelines/cdc/bi, MinIO
  from pipelines/cdc/airflow/bi, Kafka listeners from cdc/data-pipelines, Metabase 3000, metrics from Prometheus).
- **Secrets**: never in images or pipeline YAML; dev passwords only in `values-local.yaml`
  defaults. In AWS Terraform creates the Secrets (contract §10).

## Testing

```bash
make -C k8s lint              # helm lint --strict + kubeconform -strict, every chart x 3 values files
make -C k8s test-unit         # helm-unittest, and promtool for the alert rules; no cluster
make -C k8s test-integration  # kind: runtime + minio + oltp-simulator with seed and workload, contract checks
```

The smoke test uses a cluster of its own, `data-stack-smoke` (`KIND_CLUSTER`), and deletes it; `KEEP_CLUSTER=1` leaves
it and prints its kubeconfig. For one chart: `k8s/scripts/deps.sh kafka`, then `k8s/scripts/lint.sh kafka`.

kubeconform validates against Kubernetes 1.34.1 schemas and the CRD schemas of Strimzi and
the Prometheus operator, generated from the pinned charts (`scripts/crd-schemas.sh`), with
datreeio/CRDs-catalog as fallback.

Tool versions (`scripts/install-tools.sh`): helm v3.22.2, helm-unittest 1.1.0, kubeconform v0.7.0, promtool 3.17.0,
kind v0.30.0 (node v1.34.0), kubectl v1.34.1. `BIN_DIR` installs them elsewhere; each version has a variable of its
own at the top of the script.

## Upgrades

Somebody is told about a newer version in two ways. Neither edits `scripts/deps.lock`.

| What | Who tells, and how |
|------|--------------------|
| chart dependencies (`Chart.yaml`) | Dependabot opens a pull request, weekly |
| images of `values.yaml` with a version number as tag | Dependabot opens a pull request, weekly |
| images with a date tag (MinIO's `RELEASE.…`) | the workflow [chart-images.yml](../.github/workflows/chart-images.yml) fails, weekly |

Dependabot cannot compare a date tag and says nothing about it, so the workflow runs
`ci/scripts/newer_image_tags.py`, which lists the newer ones and changes nothing. Run it by hand with
`python3 ci/scripts/newer_image_tags.py`, or with *Run workflow* on GitHub.

1. In each pull request of a chart dependency, change `scripts/deps.lock` too. Without its line
   `make deps` falls back to the chart repository, with no checksum of ours. `make -C ci test-unit`
   fails until both match.
2. In a pull request of an image, change the other places that name the old tag (`git grep`): Metabase
   has its own steps ([chart](charts/metabase/AGENTS.md)), Trino is below, MinIO's two tags are also in
   `scripts/kind-smoke.sh`. The majors of PostgreSQL and MySQL stay (component contract).
3. A dependency from a new chart repository needs an entry under `registries` in
   [dependabot.yml](../.github/dependabot.yml), or Dependabot cannot reach it
   (`make -C ci test-unit` checks it).

- **Strimzi / Kafka**: bump `strimzi` in `charts/kafka/Chart.yaml` and `scripts/deps.lock`
  (sha512), check the supported `kafkaVersion`, re-run `make lint` (schemas are
  regenerated from the new CRDs). Helm does not upgrade CRDs: apply the new
  `crds/` with `kubectl apply --server-side` first.
- **Airflow chart**: bump in `Chart.yaml` + `deps.lock` (the `.sha512` next to the tgz on
  archive.apache.org); the chart enforces a minimum Airflow version.
- **Monitoring**: bump `kube-prometheus-stack` in `charts/observability/Chart.yaml` and `scripts/deps.lock`, and
  promtool in `scripts/install-tools.sh` to the Prometheus it installs. Helm does not upgrade CRDs: apply the
  `charts/crds/crds/` of the new chart with `kubectl apply --server-side` first.
- **Connector templates**: edit in `cdc/connectors`, then `make -C k8s sync-connectors`
  (`make lint` fails while the copy is stale).
- **Trino**: change the tag in `charts/trino/values.yaml`, `Chart.yaml` and its test, then `make -C analytics test-integration`,
  which starts it with the files of the chart.
- **Contract names**: see RUNTIME_CONTRACT.md: change file, charts, tests, Terraform and
  pipelines together.

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `found in Chart.yaml, but missing in charts/ directory` | run `make -C k8s deps` |
| `values don't meet the specifications of the schema` | typo in a top-level key: see values.yaml |
| `helm install oltp` times out | it was run with `--wait`; run without (hooks gate readiness) |
| seed Job `ErrImageNeverPull` | `kind load docker-image oltp-simulator:dev` |
| KafkaConnect build fails to push | `connect.build.output.pushSecret` missing or without push rights |
| Connect pod `ImagePullBackOff` on kind | `make -C cdc image-strimzi && kind load docker-image cdc-connect-strimzi:dev` |
| `CreateContainerConfigError` in a processor pod | a `db-*` / `lake-*` object is missing in `data-pipelines`; check the install order |
| Airflow tasks `Forbidden` creating pods | task SA not in `rbac.airflowServiceAccounts`, or Airflow release not named `airflow` |
| `catalog-register` failed, or a table is missing in Trino | [charts/trino](charts/trino/README.md#when-something-is-wrong) |
| an alert says something is missing or down, but it runs | its metrics are not switched on, or the NetworkPolicy blocks Prometheus: [RUNBOOK](charts/observability/RUNBOOK.md) |
| connector `FAILED` | `kubectl -n cdc get kafkaconnector -o yaml` (status), DB users from the bootstrap Jobs |
