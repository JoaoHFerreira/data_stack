# Module `github_oidc`

GitHub Actions OIDC provider (once per account) and three roles per environment: `<project>-<env>-gha-terraform-plan` (ReadOnlyAccess + state read/lock, from pull requests and main), `<project>-<env>-gha-terraform-apply` (stack services, IAM only on `<project>-<env>-*`, from the GitHub Environment only, cannot touch the CI roles), `<project>-<env>-gha-ecr-push` (push to `<project>-<env>/*`, from main and v* tags).

## Notes

- Trust pins `aud` and `sub` (repo + ref / environment); no wildcard repositories.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `github_repository` | GitHub repository allowed to assume the roles, as <owner>/<repo>. | `string` | `required` |
| `create_oidc_provider` | Create the account's token.actions.githubusercontent.com provider (once per account). false: pass oidc_provider_arn. | `bool` | `true` |
| `oidc_provider_arn` | Existing GitHub OIDC provider ARN when create_oidc_provider = false. | `string` | `null` |
| `github_environment` | GitHub Environment that gates terraform apply (protection rules / required reviewers). Default: the environment name. | `string` | `null` |
| `plan_refs` | Git refs (besides pull requests) allowed to run terraform plan. | `list(string)` | `["refs/heads/main"]` |
| `push_refs` | Git ref patterns allowed to push images (StringLike). | `list(string)` | `["refs/heads/main", "refs/tags/v*"]` |
| `state_bucket_arn` | ARN of the Terraform state bucket (state_backend module). | `string` | `required` |
| `state_kms_key_arn` | ARN of the state bucket's KMS key. | `string` | `required` |
| `apply_permissions_boundary_arn` | Optional permissions boundary for the apply role. | `string` | `null` |

## Outputs

| Name | Description |
|------|-------------|
| `role_arns` | Role ARN per purpose: plan, apply, ecr_push (GitHub: aws-actions/configure-aws-credentials role-to-assume). |
| `role_names` | Role name per purpose: <project>-<env>-gha-terraform-plan / -gha-terraform-apply / -gha-ecr-push. |
| `oidc_provider_arn` | ARN of the GitHub OIDC provider. |
| `trust_policies` | Trust policy JSON per role (review and tests). |
| `policies` | Inline policy JSON per role (review and tests). |
<!-- END_TF_DOCS -->
