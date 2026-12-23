# minio chart

Local S3 lake: single-node MinIO StatefulSet (non-root, read-only root fs) and a post-install Job creating `buckets` (default `lake`). Local only: `values-aws.yaml` sets `enabled: false` and renders nothing.

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install minio k8s/charts/minio -n lake -f k8s/charts/minio/values-local.yaml --wait
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/minio.yaml`: SA, root and reader Secrets, Service `minio` (9000/9001), StatefulSet, bucket Job, NetworkPolicy

## Notes

Images are Pigsty's community build of MinIO (`pgsty/minio`, `pgsty/mc`), because MinIO no longer publishes free images; see AGENTS.md, "Decisions".

The Job also makes a second user that only reads (`auth.reader`, for the [data portal](../../../portal/README.md)),
with the rights in [files/read-only-policy.json](files/read-only-policy.json): list the bucket, and get objects
below `bronze/`, `silver/`, `gold/`, `quality/` and `_runs/silver/` (run records of the silver jobs). Its keys are in the Secret `minio-reader` (or
`auth.reader.existingSecret`); locally it has the development password of the root user.

Keys must match `lake.credentials` of pipeline-runtime (both default to `minioadmin` / `minioadmin-dev-only`). Console: `kubectl -n lake port-forward svc/minio 9001`.

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=minio VALUES=local
```
