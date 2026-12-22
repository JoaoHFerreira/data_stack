# cdc-applier chart

CDC applier (cdc/CDC_SPEC.md): one Deployment per job in continuous mode (1 replica, Recreate, 60 s grace), optional CronJobs for `--once` and `--maintenance`; job files from `jobs.<name>.spec` mounted at `/jobs/<name>.yaml`; env from `lake-config`, optional `lake-s3-credentials` and `kafka-config`; service account `cdc-applier` from pipeline-runtime.

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install cdc-applier k8s/charts/cdc-applier -n cdc -f k8s/charts/cdc-applier/values-local.yaml
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/applier.yaml`: jobs ConfigMap, Deployments, CronJobs, optional SA, deny-ingress NetworkPolicy

## Notes

Job paths carry the bucket (`s3://lake/...`): Terraform must override `jobs.*.spec` paths with the AWS bucket. No probes: the applier exits non-zero on fatal errors. `metrics.enabled` opens port 9108 on the continuous Deployments, for the [observability chart](../observability/README.md).

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=cdc-applier VALUES=local
```
