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

## Dashboards on gold

Off by default. With the [trino chart](../trino/README.md) installed, switch it on:

```bash
helm install metabase k8s/charts/metabase -n bi -f k8s/charts/metabase/values-local.yaml --set gold.enabled=true
kubectl -n bi port-forward svc/metabase 3000:80
kubectl -n bi get secret metabase-admin -o jsonpath='{.data.password}' | base64 -d      # the user is admin@example.com
```

A Job then creates the administrator, connects Metabase to Trino and publishes the dashboards of
[analytics/dashboards](../../../analytics/README.md#dashboards), with the formulas of `analytics/metrics`, after every install and upgrade. With Terraform it is on
when `releases.trino` is.

**The administrator.** Without this Job, the first person who opens Metabase creates the administrator. With it, Helm
makes a random password at the first install and keeps it in the Secret `metabase-admin`, which also stays after `helm uninstall`,
like the database. It is in no file. Metabase reads it only once: to change the password, change it in Metabase and then in
the Secret. To bring your own, create a Secret with the keys `email` and `password` and set `gold.admin.existingSecret`.
Do that too when Metabase already has an administrator.

| You see | Do |
|---|---|
| the Job says `cannot log in` | the Secret does not have the administrator's password: see above |
| the Job says that it could not connect to the database | Trino is not installed or not ready: `kubectl -n bi get pods` |
| a card is under `failing`, or empty | [registration in Trino](../../../analytics/README.md#registration-in-trino) explains both |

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
- `templates/gold.yaml`: with `gold.enabled`, Secret `metabase-admin`, ConfigMap and Job `metabase-dashboards`

## Notes

Metabase needs a writable root filesystem (plugins, H2 temp); everything else is restricted. Data sources: `db-*` ConfigMaps and `*-bronze-reader` Secrets exist in `bi`.

## Tests

```bash
make -C analytics test-integration   # Metabase in Docker: the connection, the dashboards and their numbers
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=metabase VALUES=local
```
