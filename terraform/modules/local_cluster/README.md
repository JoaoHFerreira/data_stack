# Module `local_cluster`

kind cluster (tehcyx/kind) equivalent to k8s/kind/cluster.yaml: pinned kindest/node v1.34 (EKS default version), repository mounted at /data-stack, containerd `certs.d` for a local registry; optional workers.

## Notes

- Images are loaded with `kind load docker-image <img> --name data-stack` (registry empty locally).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `name` | kind cluster name (k8s/kind/cluster.yaml uses data-stack). | `string` | `data-stack` |
| `node_image` | kindest/node image, pinned by digest (same as k8s/kind/cluster.yaml). | `string` | `see variables.tf` |
| `workers` | Number of worker nodes (0: everything on the control plane, the k8s smoke-test shape). | `number` | `0` |
| `repo_root` | Absolute path of the repository, mounted read-only at /data-stack (Airflow localDags). null: not mounted. | `string` | `null` |
| `kubeconfig_path` | Where the provider writes the cluster's kubeconfig. null: the provider default (~/.kube/config merge). | `string` | `null` |

## Outputs

| Name | Description |
|------|-------------|
| `name` | Cluster name (kind load docker-image --name <name>). |
| `endpoint` | API server endpoint. |
| `client_certificate` | Client certificate (PEM). |
| `client_key` | Client key (PEM). |
| `cluster_ca_certificate` | Cluster CA (PEM). |
| `kubeconfig_path` | kubeconfig file of the cluster. |
<!-- END_TF_DOCS -->
