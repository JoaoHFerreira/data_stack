# processor-job chart

Developer convenience: run any processor image once as a Job with the runtime contract (service account, `lake-config`, optional `lake-s3-credentials`, Secret keys as env, optional job file at /jobs), the same way Airflow's `kubernetes_pod` runs it.

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install try k8s/charts/processor-job -n data-pipelines --set image.repository=rust-bronze --set-json 'args=["--job","/jobs/job.yaml"]' --set-json 'jobFile={"name":"job.yaml","content":{"version":1}}'
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/job.yaml`: optional job-file ConfigMap + Job

## Notes

Uninstall the release to run it again (Jobs are immutable). `ttlSecondsAfterFinished` removes the Job after a day.

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=processor-job VALUES=local
```
