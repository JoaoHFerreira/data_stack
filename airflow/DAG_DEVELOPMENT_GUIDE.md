# Pipeline development guide

From a processing script to a scheduled pipeline, locally on kind and then in a cloud
cluster. The YAML format itself is described in [README.md](README.md#pipeline-reference).

```mermaid
sequenceDiagram
    participant You
    participant Kind as kind cluster
    participant AF as Airflow
    participant Pod as Processor pod
    You->>You: 1. processor image (processors/<engine>/<layer>/)
    You->>Kind: 2. kind load docker-image
    You->>AF: 3. domains/<domain>/<pipeline>.yaml
    AF->>AF: generate_dags.py builds the DAG
    You->>AF: 4. trigger (UI or CLI)
    AF->>Kind: KubernetesPodOperator creates the pod
    Kind->>Pod: run image with arguments and secrets
    Pod-->>AF: logs, exit code
```

## 1. Local Kubernetes with kind

```bash
curl -Lo ./kind https://kind.sigs.k8s.io/dl/v0.20.0/kind-linux-amd64
chmod +x ./kind && mkdir -p ~/.local/bin && mv ./kind ~/.local/bin/
kind create cluster --name airflow-dev
kubectl cluster-info --context kind-airflow-dev
```

Airflow reads the cluster from `~/.kube/config`, mounted into its containers, through
the `kubernetes_default` connection defined in `docker-compose.yml`.

> kind writes `server: https://127.0.0.1:<port>` into the kubeconfig, which the Airflow
> containers cannot reach. Either give Airflow a kubeconfig whose server is
> `https://airflow-dev-control-plane:6443` and attach the kind node to the compose
> network (`docker network connect airflow_default airflow-dev-control-plane`), or run
> Airflow with host networking.

## 2. The processor image

Processing code never runs inside Airflow. Package it as an image whose entrypoint is a
CLI: the bronze, silver and CDC processors in [`processors/`](../processors) and
[`cdc/`](../cdc) take a job file (`--job` / `--job-json`) and report a JSON result on
stdout. For a new processor, follow the same contract.

```bash
docker build -f processors/duckdb/bronze/Dockerfile -t duckdb-bronze:latest processors/duckdb/bronze
kind load docker-image duckdb-bronze:latest --name airflow-dev
```

Use `image_pull_policy: Never` for images loaded into kind; drop it once images come from
a registry.

## 3. Secrets

Credentials go into Kubernetes secrets, never into YAML or images:

```bash
kubectl create secret generic commerce-db --from-literal=password='...'
kubectl create secret generic lake-s3 \
  --from-literal=AWS_ACCESS_KEY_ID='...' --from-literal=AWS_SECRET_ACCESS_KEY='...'
```

and are referenced by the task:

```yaml
secrets:
  - {secret: commerce-db, key: password, env: SOURCE_DB_PASSWORD}
  - {secret: lake-s3}            # every key becomes an env var of the same name
```

## 4. The pipeline

Pick the domain folder (or create one with a `_defaults.yaml`) and add a file:

```yaml
# airflow/dags/domains/sales/orders.yaml
description: Orders from the commerce database to silver
schedule: "@hourly"
tasks:
  - task_id: extract_orders
    operator: kubernetes_pod
    image: duckdb-bronze:latest
    image_pull_policy: Never
    arguments: ["--job", "/jobs/sales/orders.yaml"]
    secrets:
      - {secret: commerce-db, key: password, env: SOURCE_DB_PASSWORD}
    volumes:
      - {name: lake, host_path: /tmp/lake, mount_path: /lake}
    resources:
      requests: {cpu: 500m, memory: 512Mi}
      limits: {memory: 1Gi}
    execution_timeout: 1h
```

Validate before you push:

```bash
uv run pytest tests/dag_factory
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
