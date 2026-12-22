# airflow chart

Airflow as orchestrator only: the official apache-airflow chart 1.22.0 (dependency `airflow`, values under `airflow:`), Airflow 2.11.0 with the KubernetesExecutor, plus the runtime-contract glue every Airflow container loads through `extraEnvFrom`: ConfigMap `airflow-runtime-env` (`AIRFLOW_CONN_KUBERNETES_DEFAULT` in-cluster/data-pipelines, `DAG_FACTORY_IMAGE_REGISTRY`, `AIRFLOW_VAR_LAKE_*`, S3 remote logging), Secret `airflow-runtime-secrets` (local MinIO logs connection), local metadata Postgres (Secret `airflow-metadata`), stable webserver secret, optional local DAG hostPath volume. DAGs via git-sync (default) or baked image.

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
make -C k8s deps && helm install airflow k8s/charts/airflow -n airflow -f k8s/charts/airflow/values-local.yaml --wait --timeout 15m
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/runtime-env.yaml`: airflow-runtime-env, airflow-runtime-secrets, airflow-webserver-secret
- `templates/metadata-db.yaml`: local Postgres + Secret airflow-metadata
- `templates/local-dags.yaml`: PV/PVC airflow-dags-local (kind hostPath /data-stack/airflow/dags)

## Notes

Release name must be `airflow` and the service accounts keep their pinned names (RBAC in pipeline-runtime). The chart requires Airflow >= 2.11.0 (airflow/docker-compose.yml uses 2.11.0 too). IRSA annotations go on each `airflow.<component>.serviceAccount.annotations` (values-aws.yaml). Baked DAGs: `airflow.dags.gitSync.enabled=false` + `airflow.images.airflow`. `runtime.imageTag` is the tag of every image in the pipelines; a change needs no restart.

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=airflow VALUES=local
```
