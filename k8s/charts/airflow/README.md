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
- `templates/portal-reader.yaml`: the user of the data portal (Secret, script, Job after each install and upgrade)

## The user of the data portal

The [portal](../../../portal/README.md#airflow) shows the last run of each pipeline. For that it needs a user of
Airflow, and Airflow must take a password on its REST API, which it does not by default.
`portalReader.enabled` does both. It is on in `values-local.yaml`, off in `values.yaml` and `values-aws.yaml`.

**What the user can do.** Read DAGs, DAG runs and task instances, through a role of its own (`portal_reader`).
It cannot start, clear or change a run, nor read connections, variables, the configuration, users, logs, XCom or the
code of a DAG. The built-in role Viewer is wider: it reads logs, XCom, code, pools, datasets and import errors.
Two things to know: a task instance shows the arguments of its job, so the names of tables, columns and environment
variables (never put a password there), and the user can also sign in to the web pages and see the same there (Airflow
gives that right to every role by itself).
`portal/server/integration/test_airflow.py` asks a real Airflow each of these questions.

**What else changes.** Airflow cannot give password access to one user only. Once it is on, *every* user can call the
API with their password, also `admin`, whose default password in the official chart is known to everybody. Nothing
new is reachable from outside: the API is on the same address as the web pages. But do not switch it on in a shared
cluster before that password is changed (`airflow.createUserJob.defaultUser.password`) and the address has HTTPS.

**On.** `portalReader: {enabled: true, password: ...}`. Without `password` the chart expects a Secret
`airflow-portal-reader` with the key `password`, made by hand or by Terraform. The Job runs again with each upgrade:
it sets the password and takes away every right that somebody added to the role. It refuses a name that another user
already has. After switching it on or off in a running Airflow, restart the web pages, which read the setting when
they start:

```bash
kubectl -n airflow rollout restart deploy/airflow-webserver
```

**Off.** `portalReader: {enabled: false}`, the upgrade and that restart: no password works on the API any more. The
user stays in the database, with only its reading rights. To remove it as well:

```bash
kubectl -n airflow exec deploy/airflow-scheduler -c scheduler -- airflow users delete --username portal
```

## Notes

Release name must be `airflow` and the service accounts keep their pinned names (RBAC in pipeline-runtime). The chart requires Airflow >= 2.11.0 (airflow/docker-compose.yml uses 2.11.0 too). IRSA annotations go on each `airflow.<component>.serviceAccount.annotations` (values-aws.yaml). Baked DAGs: `airflow.dags.gitSync.enabled=false` + `airflow.images.airflow`.

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=airflow VALUES=local
```
