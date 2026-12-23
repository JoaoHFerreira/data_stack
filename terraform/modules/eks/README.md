# Module `eks`

EKS cluster with access entries (authentication mode API, no aws-auth), KMS envelope encryption of Secrets, all control-plane logs, the IAM OIDC provider for IRSA, managed node groups (on-demand `system`, spot `batch` tainted `data-stack.io/pool=batch:NoSchedule`, scale to zero), IMDSv2 hop-limit-1 launch templates with encrypted gp3, and the core add-ons (vpc-cni and ebs-csi through IRSA), plus the IRSA role for cluster-autoscaler.

## Notes

- The VPC CNI policy is on the aws-node IRSA role, never on the node role.
- Public endpoint only when `endpoint_public_access_cidrs` is non-empty.
- `desired_size` is ignored after creation, so that an autoscaler could own it. No autoscaler is installed yet, and no
  pod tolerates the taint of `batch`: that group stays at 0 nodes.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `kubernetes_version` | EKS Kubernetes version (minor). | `string` | `1.34` |
| `subnet_ids` | Private subnets for the control plane ENIs and the nodes. | `list(string)` | `required` |
| `endpoint_public_access_cidrs` | CIDRs allowed to reach the public API endpoint. [] keeps the endpoint private only (then Terraform/CI must run inside the VPC). | `list(string)` | `[]` |
| `node_groups` | Managed node groups (null = these defaults). capacity_type SPOT for the batch pool (no pod tolerates its taint yet, so nothing runs there: O57 in docs/GAPS.md). Labels/taints are applied to the Kubernetes nodes. | `map(...)` | `see variables.tf` |
| `access_entries` | IAM principals with cluster access (authentication_mode API; no aws-auth ConfigMap). policy: an EKS access policy name (AmazonEKSClusterAdminPolicy, AmazonEKSAdminPolicy, AmazonEKSAdminViewPolicy, AmazonEKSViewPolicy); namespaces: [] = cluster-wide. | `map(...)` | `{}` |
| `log_retention_days` | Retention of the control-plane logs. | `number` | `90` |
| `enabled_log_types` | Control-plane log types sent to CloudWatch. | `list(string)` | `see variables.tf` |
| `addon_versions` | Pin EKS add-on versions; null = the default version for the cluster version. | `map(string)` | `{}` |
| `deletion_protection` | Protect the cluster from deletion (prod). | `bool` | `false` |

## Outputs

| Name | Description |
|------|-------------|
| `cluster_name` | Name of the EKS cluster. |
| `cluster_endpoint` | API server endpoint. |
| `cluster_ca_certificate` | Base64 CA certificate of the API server. |
| `cluster_security_group_id` | Security group EKS attaches to the control plane and managed nodes (source for RDS/MSK ingress). |
| `oidc_provider_arn` | IAM OIDC provider ARN for IRSA trust policies. |
| `oidc_issuer` | OIDC issuer without https:// (IRSA condition keys). |
| `node_role_arn` | IAM role of the managed nodes. |
| `cluster_autoscaler_role_arn` | IRSA role for kube-system/cluster-autoscaler. |
<!-- END_TF_DOCS -->
