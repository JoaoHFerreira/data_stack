# Module `state_backend`

Terraform state bucket (versioned, SSE-KMS, public access block, TLS-only, prevent_destroy) for the S3 backend with native locking (`use_lockfile = true`, no DynamoDB).

## Notes

- Keys `<env>/terraform.tfstate`: the CI roles are scoped to their env prefix.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `bucket_suffix` | Suffix for global uniqueness; null = 8 hex chars derived from account and region. | `string` | `null` |
| `noncurrent_version_days` | Days old state versions are kept (recovery). | `number` | `90` |

## Outputs

| Name | Description |
|------|-------------|
| `bucket` | State bucket name (backend "s3" bucket). |
| `bucket_arn` | State bucket ARN. |
| `kms_key_arn` | KMS key of the state bucket (backend "s3" kms_key_id). |
<!-- END_TF_DOCS -->
