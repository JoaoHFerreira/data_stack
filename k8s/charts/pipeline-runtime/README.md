# pipeline-runtime chart

Namespaces, service accounts (IRSA), Airflow RBAC, `lake-config`, optional `lake-s3-credentials`, ResourceQuota/LimitRange and default-deny NetworkPolicies: sections 1-4 of RUNTIME_CONTRACT.md. **Install first**, in any namespace (`default`).

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install runtime k8s/charts/pipeline-runtime -f k8s/charts/pipeline-runtime/values-local.yaml --wait
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/namespaces.yaml`: the six contract namespaces with PSA labels and keep policy
- `templates/serviceaccounts.yaml`: one SA per runtime role, IRSA annotation from `roleArn`
- `templates/rbac.yaml`: Role/RoleBinding `airflow-pod-launcher` in each namespace of `rbac.namespaces` (data-pipelines, cdc)
- `templates/lake-config.yaml`: `lake-config` ConfigMap (+ `lake-s3-credentials`) per namespace
- `templates/column-check.yaml`: ConfigMap `column-check`, the script and the table definitions of [analytics/](../../../analytics/README.md#columns-that-nobody-described), for the task `check_columns`
- `templates/quota.yaml`: ResourceQuota + LimitRange of data-pipelines
- `templates/networkpolicies.yaml`: default-deny-ingress + allow-same-namespace

## Notes

Terraform passes `serviceAccounts.<name>.roleArn`, `lake.bucket`, `lake.region` (yamlencode). Uninstalling keeps namespaces (`namespaces.keep`).

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=pipeline-runtime VALUES=local
```
