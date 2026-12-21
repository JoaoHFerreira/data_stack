# Module `irsa_role`

Generic IRSA role: trust on the cluster OIDC provider with exact `sub = system:serviceaccount:<ns>:<sa>` (no wildcards) and `aud = sts.amazonaws.com`, an optional inline policy and managed policies.

## Notes

- `attach_policy` must be known at plan time even when the policy JSON is not.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `name` | IAM role name. Convention: <project>-<env>-<service account> (k8s/RUNTIME_CONTRACT.md §2). | `string` | `required` |
| `oidc_provider_arn` | ARN of the cluster's IAM OIDC provider (eks module output oidc_provider_arn). | `string` | `required` |
| `oidc_issuer` | OIDC issuer host and path without https:// (eks module output oidc_issuer). | `string` | `required` |
| `service_accounts` | Kubernetes service accounts allowed to assume the role (trust condition sub = system:serviceaccount:<namespace>:<name>). | `list(...)` | `required` |
| `policy_json` | Inline policy document (JSON) attached to the role. null: no inline policy. | `string` | `null` |
| `managed_policy_arns` | Managed policies attached to the role (e.g. AWS-managed policies of EKS add-ons). | `list(string)` | `[]` |
| `permissions_boundary_arn` | Optional permissions boundary for the role. | `string` | `null` |
| `max_session_duration` | Maximum session duration in seconds. | `number` | `3600` |
| `tags` | Tags for the role. | `map(string)` | `{}` |
| `attach_policy` | Attach policy_json (must be known at plan time, unlike the policy itself). | `bool` | `true` |

## Outputs

| Name | Description |
|------|-------------|
| `arn` | ARN of the role (annotate the service account with eks.amazonaws.com/role-arn). |
| `name` | Name of the role. |
| `trust_policy` | The role's trust policy (JSON). |
<!-- END_TF_DOCS -->
