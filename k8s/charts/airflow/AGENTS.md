# AGENTS.md — k8s/charts/airflow

Airflow as orchestrator only: the official apache-airflow chart 1.22.0 (dependency `airflow`, values under `airflow:`), Airflow 2.11.0 with the KubernetesExecutor, plus the runtime-contract glue every Airflow container loads through `extraEnvFrom`: ConfigMap `airflow-runtime-env` (`AIRFLOW_CONN_KUBERNETES_DEFAULT` in-cluster/data-pipelines, `DAG_FACTORY_IMAGE_REGISTRY`, `AIRFLOW_VAR_LAKE_*`, S3 remote logging), Secret `airflow-runtime-secrets` (local MinIO logs connection), local metadata Postgres (Secret `airflow-metadata`), stable webserver secret, optional local DAG hostPath volume. DAGs via git-sync (default) or baked image.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/runtime-env.yaml` — airflow-runtime-env, airflow-runtime-secrets, airflow-webserver-secret
- `templates/metadata-db.yaml` — local Postgres + Secret airflow-metadata
- `templates/local-dags.yaml` — PV/PVC airflow-dags-local (kind hostPath /data-stack/airflow/dags)
- `templates/portal-reader.yaml` — user of the data portal: Secret, ConfigMap and hook Job; off by default
- `files/portal_reader.py` — a **link** to [airflow/jobs/portal_reader.py](../../../airflow/jobs/portal_reader.py); edit there
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/airflow
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.

## Gotchas

- `portalReader.enabled` opens the API to the password of every user, not only the portal's (README.md, "The user of
  the data portal"). Keep it off in `values.yaml` and `values-aws.yaml`; the tests check both.
- `AIRFLOW__API__AUTH_BACKENDS` has the session last. The last one answers a request without a sign-in, and basic
  auth would open a password window of the browser on the web pages.
- A changed `airflow-runtime-env` does not restart the pods: `kubectl rollout restart` does.

Release name must be `airflow` and the service accounts keep their pinned names (RBAC in pipeline-runtime). The chart requires Airflow >= 2.11.0 (airflow/docker-compose.yml uses 2.11.0 too). IRSA annotations go on each `airflow.<component>.serviceAccount.annotations` (values-aws.yaml). Baked DAGs: `airflow.dags.gitSync.enabled=false` + `airflow.images.airflow`.
