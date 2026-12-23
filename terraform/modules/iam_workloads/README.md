# Module `iam_workloads`

IRSA roles of the runtime service accounts (RUNTIME_CONTRACT.md §2), named `<project>-<env>-<sa>`, with S3 permissions per lake prefix: bronze-runner writes raw/bronze and appends run records to _runs/bronze (no delete); silver-runner reads bronze and _runs/bronze, writes silver/quarantine/quality and appends run records to _runs/silver (no delete); gold-runner reads silver, writes gold and adds the results of its rules to quality/gold (no delete); cdc-applier writes silver, _cdc and the bronze/cdc changelog; airflow appends airflow-logs (no delete); metabase reads gold; oltp-simulator has no permissions.

## Notes

- ListBucket is limited to the role's prefixes (`s3:prefix`), KMS to the lake key via S3 only.
- No `Resource: "*"`, no `s3:*` (asserted by the tests).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `oidc_provider_arn` | ARN of the EKS cluster's IAM OIDC provider. | `string` | `required` |
| `oidc_issuer` | OIDC issuer without https:// (eks module output oidc_issuer). | `string` | `required` |
| `lake_bucket_arn` | ARN of the lake bucket (lake module output bucket_arn). | `string` | `required` |
| `lake_kms_key_arn` | ARN of the lake KMS key (lake module output kms_key_arn). | `string` | `required` |
| `lake_prefixes` | Top-level prefixes of the lake bucket (lake module output prefixes); every prefix a role names must be one of them. | `list(string)` | `required` |
| `workloads` | Runtime roles of k8s/RUNTIME_CONTRACT.md §2, keyed by role key; the IAM role is named <project>-<env>-<key>. S3 access is granted per top-level lake prefix: read             s3:GetObject (+ ListBucket limited to the prefix) write            Get/Put/DeleteObject + multipart (overwrite, Delta commits, VACUUM) write_no_delete  Get/PutObject + multipart (append-only, e.g. Airflow logs) service_accounts defaults to [<key>] in <namespace>. extra_policy_json: a policy document whose statements are appended (e.g. MSK access for cdc-connect). A workload without any permission gets a role without policy (uniform IRSA annotations). | `map(...)` | `see variables.tf` |
| `permissions_boundary_arn` | Optional permissions boundary for every workload role. | `string` | `null` |

## Outputs

| Name | Description |
|------|-------------|
| `role_arns` | IRSA role ARN per workload key (bronze-runner, silver-runner, ..., airflow): the values of serviceAccounts.<key>.roleArn. |
| `role_names` | IRSA role name per workload key. |
| `policies` | Inline policy JSON per workload key (for review and tests). |
| `trust_policies` | Trust policy JSON per workload key (for review and tests). |
<!-- END_TF_DOCS -->
