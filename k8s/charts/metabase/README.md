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

## Upgrade

A newer Metabase migrates its application database when it starts, and **the older version cannot
run on the migrated database**: the only way back is a backup taken before. The Deployment rolls
pods one by one, which would run the old and the new version on one database, so stop Metabase
first:

1. `kubectl -n bi scale deployment/metabase --replicas=0`
2. Back up the application database.
   Local: `kubectl -n bi exec metabase-appdb-0 -- pg_dump -U metabase -Fc metabase > metabase.dump`.
   EKS: take a snapshot of the RDS instance, or `pg_dump` its `metabase` database.
3. Run `helm upgrade` with the values of the install, plus `--set replicas=1` where there are more,
   so one pod migrates. When it is healthy, run it again without that setting.
   With Terraform, the same override is `release_overrides`; check the running image afterwards.

To go back, stop Metabase again, restore the backup into an empty database, and install the
previous version of the chart. Do not rely on Metabase's `migrate down`
([why](../../../metabase/README.md#upgrade)).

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
