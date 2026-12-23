# AGENTS.md: terraform/modules/k8s_secrets

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- Secrets are read as ephemeral values and written through `data_wo`: no value reaches the plan or the state. Never
  use a data source or `data` here.
- `namespaces` has to follow RUNTIME_CONTRACT.md §5. A name that is not in it goes to `data-pipelines`.
- `strict_json = false` only in unit tests, because Terraform cannot mock ephemeral resources.
- `namespaces_ready` and the output `ready` give the order: charts `runtime`, then the Secrets, then the charts that
  read them.

## Gotchas

- The default of `namespaces` leaves out `sources` for `db-*-bronze-reader` and `db-*-debezium`, and `aws_stack` does
  not change it. The `db-bootstrap` Jobs read both there (§5), so on AWS they would not start. Not fixed, and not
  tried on AWS.
- Write-only data is sent again only when `revision` changes. Terraform shows no difference when a value in Secrets
  Manager is a new one.
- `airflow-metadata` and `metabase-appdb` hold a copy of the master password of the instance `platform`. RDS replaces
  that password by itself, and then the copy is the old one until `revision` changes.
- `ready` changes when a Secret is made again, not when its content changes: a pod that read a Secret as an
  environment variable needs a restart.
- The databases `airflow` and `metabase` are not made here. RDS makes the first with the instance; an operator makes
  the second, once.
