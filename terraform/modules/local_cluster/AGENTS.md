# AGENTS.md: terraform/modules/local_cluster

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The cluster is the one of [k8s/kind/cluster.yaml](../../../k8s/kind/cluster.yaml): name, node image, mount, registry
  folder. Change both. The test compares this module with values written in the test, not with that file.

## Gotchas

- Images are loaded with `kind load docker-image <img> --name data-stack`; there is no registry locally.
- Without `repo_root` the repository is not mounted, and Airflow finds no DAGs.
- In some sandboxes kind stops at `wait-control-plane`: that is the host, not the module.
