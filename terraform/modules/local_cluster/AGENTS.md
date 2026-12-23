# AGENTS.md: terraform/modules/local_cluster

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The cluster is the one of [k8s/kind/cluster.yaml](../../../k8s/kind/cluster.yaml): name, node image, mount, registry
  folder. Change both: [ci/tests/test_kind_cluster.py](../../../ci/tests/test_kind_cluster.py) compares them, and reads
  the `.tf` files as text (`make -C ci test-unit`, without Terraform).

## Gotchas

- Images are loaded with `kind load docker-image <img> --name data-stack`; there is no registry locally.
- Without `repo_root` the repository is not mounted, and Airflow finds no DAGs.
- In some sandboxes kind stops at `wait-control-plane`: that is the host, not the module.
