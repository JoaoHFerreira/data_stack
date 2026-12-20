# metabase chart

Metabase (BI) with its application DB: a local Postgres StatefulSet, or external (RDS) through Secret `appDb.external.existingSecret` (keys host, port, dbname, user, password); optional Ingress and PDB; NetworkPolicy opening port 3000.

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install metabase k8s/charts/metabase -n bi -f k8s/charts/metabase/values-local.yaml
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/metabase.yaml`: app DB (local), Service, Deployment, PDB, Ingress, NetworkPolicy

## Notes

Metabase needs a writable root filesystem (plugins, H2 temp); everything else is restricted. Data sources: `db-*` ConfigMaps and `*-bronze-reader` Secrets exist in `bi`.

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=metabase VALUES=local
```
