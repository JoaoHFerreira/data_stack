# AGENTS.md: terraform/modules/databases

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The keys of `instances` are the names of the sources in RUNTIME_CONTRACT.md §5, plus `platform` for the application
  databases of Airflow and Metabase. `cdc = false` there leaves out the settings of logical replication and binlog.
- `backup_retention_days` is at least 1: MySQL on RDS writes a binlog only when backups are on.
- Security group rules are keyed by position, because the IDs are not known before the cluster exists.
- The master user is `postgres` or `root`, with a password that RDS makes and keeps in Secrets Manager.

## Gotchas

- Nothing sets the binlog retention of MySQL: a parameter group cannot, and the `db-bootstrap` Job of the simulator
  does not. An operator runs `CALL mysql.rds_set_configuration('binlog retention hours', 24);` once
  ([../../README.md](../../README.md)). Without it RDS deletes a binlog as soon as it can, and a connector that was
  away has to read everything again.
- Parameters with `pending-reboot` apply at the next reboot of the instance.
- `deletion_protection = true` also means a final snapshot, kept backups, and changes that wait for the maintenance
  window (`apply_immediately`).
