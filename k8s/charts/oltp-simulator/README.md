# oltp-simulator chart

Source databases of RUNTIME_CONTRACT.md section 5: Postgres 16 `commerce` (wal_level=logical) and MySQL 8.0 `operations` (ROW/FULL binlog, GTID), or `ExternalName` Services to RDS; `db-*` ConfigMaps and Secrets in the consumer namespaces; hook Jobs creating the users `oltp`, `bronze_reader`, `debezium`, `catalog_reader` and the Debezium signal/heartbeat tables; the seed Job (`seed --apply-schema --if-empty`) and the `simulate` workload (oltp_simulator/README.md, Deployment requirements).

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install oltp k8s/charts/oltp-simulator -n sources -f k8s/charts/oltp-simulator/values-local.yaml   # no --wait
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/_local.tpl`: DB hosts and the simulator env (OLTP_PG_*, OLTP_MYSQL_*)
- `templates/postgres.yaml`: Service `commerce-postgres` (+ StatefulSet, or ExternalName)
- `templates/mysql.yaml`: Service `operations-mysql` (+ StatefulSet, or ExternalName)
- `templates/db-config.yaml`: ConfigMaps `db-commerce`, `db-operations` per namespace
- `templates/secrets.yaml`: `db-<source>-<user>` Secrets (credentials.create)
- `templates/bootstrap.yaml`: bootstrap SQL ConfigMap + two hook Jobs (weight -10)
- `templates/simulator.yaml`: seed hook Job (weight 0) and workload Deployment
- `templates/networkpolicy.yaml`: DB ingress from data-pipelines, cdc, sources, bi

## Notes

Do not use `--wait`: Helm would wait for the workload before running the seed hook. In AWS (`values-aws.yaml`) the DBs are RDS, Terraform creates the `db-*` Secrets including `db-*-admin` (master user) used by the bootstrap Jobs.

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=oltp-simulator VALUES=local
```
