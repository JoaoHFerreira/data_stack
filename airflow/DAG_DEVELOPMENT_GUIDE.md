# Pipeline development guide

From a processing script to a scheduled pipeline, locally on kind and then in a cloud
cluster. The YAML format itself is described in [README.md](README.md#pipeline-reference).

```mermaid
sequenceDiagram
    participant You
    participant Kind as kind cluster
    participant AF as Airflow
    participant Pod as Processor pod
    You->>You: 1. processor image (processors/ENGINE/LAYER/)
    You->>Kind: 2. kind load docker-image
    You->>AF: 3. domains/DOMAIN/PIPELINE.yaml
    AF->>AF: generate_dags.py builds the DAG
    You->>AF: 4. trigger (UI or CLI)
    AF->>Kind: KubernetesPodOperator creates the pod
    Kind->>Pod: run image with arguments and secrets
    Pod-->>AF: logs, exit code
```

## 1. Local Kubernetes with kind

This guide runs Airflow with docker compose and only the pods on kind, the quickest loop for
one pipeline. To run the whole platform (lake, databases, Airflow in the cluster), use the
[k8s quickstart](../k8s/README.md#quickstart-on-kind) instead.

```bash
make -C k8s tools && export PATH=$PWD/k8s/.bin:$PATH      # pinned kind and kubectl
kind create cluster --name data-stack
kubectl cluster-info --context kind-data-stack
```

Airflow reads the cluster from the kubeconfig that `AIRFLOW_KUBECONFIG` names in `airflow/.env`
([README.md](README.md#the-cluster-of-the-pods)), mounted into its containers, through
the `kubernetes_default` connection defined in `docker-compose.yml`.

> kind writes `server: https://127.0.0.1:<port>` into the kubeconfig, which the Airflow
> containers cannot reach. Either give Airflow a kubeconfig whose server is
> `https://data-stack-control-plane:6443` and attach the kind node to the compose
> network (`docker network connect airflow_default data-stack-control-plane`), or run
> Airflow with host networking.

## 2. The processor image

Processing code never runs inside Airflow. Package it as an image whose entrypoint is a
CLI: the bronze, silver and CDC processors in [`processors/`](../processors) and
[`cdc/`](../cdc) take a job file (`--job` / `--job-json`) and report a JSON result on
stdout. For a new processor, follow the same contract.

```bash
make -C processors/duckdb/bronze image            # duckdb-bronze:dev
kind load docker-image duckdb-bronze:dev --name data-stack
```

Use `image_pull_policy: Never` for images loaded into kind; drop it once images come from
a registry.

## 3. Secrets and the service account

Credentials go into Kubernetes secrets, never into YAML or images. The charts of the whole platform make the names below
([RUNTIME_CONTRACT.md](../k8s/RUNTIME_CONTRACT.md)); in this empty cluster you make them yourself:

```bash
kubectl create serviceaccount bronze-runner
kubectl create secret generic db-commerce-bronze-reader --from-literal=password='...'
kubectl create secret generic lake-s3-credentials \
  --from-literal=AWS_ACCESS_KEY_ID='...' --from-literal=AWS_SECRET_ACCESS_KEY='...'
```

and are referenced by the task:

```yaml
secrets:
  - {secret: db-commerce-bronze-reader, key: password, env: SOURCE_DB_PASSWORD}
  - {secret: lake-s3-credentials}   # every key becomes an env var of the same name
```

## 4. The pipeline

Pick the domain folder (or create one with a `_defaults.yaml`) and add a file. This `sales`
pipeline is a made-up example; for a complete real one read
[commerce/lake_daily.yaml](dags/domains/commerce/lake_daily.yaml):

```yaml
# airflow/dags/domains/sales/orders.yaml
description: Orders from the commerce database to silver
schedule: "@hourly"
tasks:
  - task_id: extract_orders
    operator: kubernetes_pod
    image: duckdb-bronze:dev
    image_pull_policy: Never
    service_account_name: bronze-runner
    arguments: ["--job", "/jobs/sales/orders.yaml"]
    secrets:
      - {secret: db-commerce-bronze-reader, key: password, env: SOURCE_DB_PASSWORD}
    volumes:
      - {name: lake, host_path: /tmp/lake, mount_path: /lake}
    resources:
      requests: {cpu: 500m, memory: 512Mi}
      limits: {memory: 1Gi}
    execution_timeout: 1h
```

A pipeline that needs the tables of others can wait for them in place of a time:
[Waiting for tables](README.md#waiting-for-tables).

Check it before you push, from the root of the repository ([what it checks](README.md#checking-a-pipeline)):

```bash
make -C airflow check-pipelines FILE=dags/domains/sales/orders.yaml
make -C airflow test-unit
```

## 5. Run it

```bash
docker compose exec airflow-scheduler airflow dags list | grep sales__
docker compose exec airflow-scheduler airflow dags trigger sales__orders --conf '{"since": "2025-06-01"}'
docker compose exec airflow-scheduler airflow dags list-import-errors
kubectl get pods -w
```

`airflow dags test sales__orders 2025-01-01` runs the whole DAG in the foreground, which
is the quickest loop while developing.

## 6. Cloud clusters (GKE, EKS, AKS)

The pipelines do not change. What changes:

| Local | Cloud |
|-------|-------|
| `kubernetes_default`: `{"kube_config_path": "/home/airflow/.kube/config"}` | `{"in_cluster": true, "namespace": "data"}` when Airflow runs in the cluster |
| `kind load docker-image` | push to a registry; image names like `ghcr.io/org/duckdb-bronze:1.2.0` |
| `image_pull_policy: Never` | remove it (or put it in a local-only domain default) |
| `host_path` volumes | object storage (S3) or `pvc` volumes |

Pin image tags in production pipelines rather than `latest`, so a run is reproducible.

## Troubleshooting

| Symptom | Cause and fix |
|---------|---------------|
| The DAG does not appear | The scheduler log has `Skipping pipeline <file>: <reason>`; run `uv run pytest tests/dag_factory` for the same message |
| `ErrImageNeverPull` / `ImagePullBackOff` | the image is not loaded into kind (`kind load docker-image ...`) or the name differs |
| `CreateContainerConfigError` | a secret or key named in `secrets:` does not exist: `kubectl get secret <name> -o yaml` |
| `Invalid kube-config file` / connection refused | see the kind networking note in section 1 |
| Task stuck in `queued` | worker not healthy: `docker compose ps`, `docker compose logs airflow-worker` |
| `Invalid arguments were passed to ...` | a task key is not an argument of that operator: check the spelling |
