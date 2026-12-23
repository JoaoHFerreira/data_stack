# AGENTS.md — k8s/charts/oltp-simulator

Source databases of RUNTIME_CONTRACT.md section 5: Postgres 16 `commerce` (wal_level=logical) and MySQL 8.0 `operations` (ROW/FULL binlog, GTID), or `ExternalName` Services to RDS; `db-*` ConfigMaps and Secrets in the consumer namespaces; hook Jobs creating the users `oltp`, `bronze_reader`, `debezium`, `catalog_reader` and the Debezium signal/heartbeat tables; the seed Job (`seed --apply-schema --if-empty`) and the `simulate` workload (oltp_simulator/README.md, Deployment requirements).

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/_local.tpl` — DB hosts and the simulator env (OLTP_PG_*, OLTP_MYSQL_*)
- `templates/postgres.yaml` — Service `commerce-postgres` (+ StatefulSet, or ExternalName)
- `templates/mysql.yaml` — Service `operations-mysql` (+ StatefulSet, or ExternalName)
- `templates/db-config.yaml` — ConfigMaps `db-commerce`, `db-operations` per namespace
- `templates/secrets.yaml` — `db-<source>-<user>` Secrets (credentials.create)
- `templates/bootstrap.yaml` — bootstrap SQL ConfigMap + two hook Jobs (weight -10)
- `templates/simulator.yaml` — seed hook Job (weight 0) and workload Deployment
- `templates/networkpolicy.yaml` — DB ingress from data-pipelines, cdc, sources, bi
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/oltp-simulator
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.

## Gotchas

- After an install or upgrade the order is: the ConfigMap of the scripts, the bootstrap Jobs (weight -10), the seed
  (0). The bootstrap creates the users; the right to read the tables of `commerce` is given by the simulator when it
  creates them (`schema apply`, part of the seed). Before the seed has run, `bronze_reader` and `debezium` read
  nothing there.
- With `postgres.enabled` or `mysql.enabled` false, the chart fails without the `external.host` of that database.
- An upgrade runs the bootstrap again and sets the passwords of the users to what the Secrets say: this is how a rotated
  password reaches the databases.

`catalog_reader` (data portal) sees the names of tables and columns and no row. Its Secret is optional in the bootstrap
Jobs: Terraform does not create it yet, and then the user is not created. Without it the others work as before.

Do not use `--wait`: Helm would wait for the workload before running the seed hook. In AWS (`values-aws.yaml`) the DBs are RDS, Terraform creates the `db-*` Secrets including `db-*-admin` (master user) used by the bootstrap Jobs.
