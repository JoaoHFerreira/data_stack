# AGENTS.md: terraform/modules/platform

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- Only the helm provider. What needs the Kubernetes provider, the Secrets on AWS, is in `k8s_secrets`.
- `release_overrides` is merged last. Its keys are the release names (`cdc-applier`, `oltp`), and an unknown one is
  refused.
- The order of the releases comes from `depends_on`; `secrets_ready` in the description of a release makes it wait for
  the Secrets.
- Trino and MinIO are never installed on AWS, whatever `releases` says.
- `tags` in `main.tf` lists the images whose tag this module sets, those that a chart runs. The images of the pipelines
  get theirs from Airflow, not from here.

## Gotchas

- Run `make -C k8s deps` first: the charts of others and the library chart are not in Git.
- The jobs of the applier are read from the values of its chart, and `s3://lake/` and the address of Kafka in them are
  replaced as text. Another way to write either in `values.yaml` reaches AWS unchanged.
- `oltp` is installed without waiting: its Jobs run after the installation. Terraform says "created" also when they
  fail.
- Metrics are switched on by `releases.observability`, and alerts only for the releases that are installed.
