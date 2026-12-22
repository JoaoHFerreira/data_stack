# Module `registry`

One ECR repository per image (`<project>-<env>/<image>`): immutable tags, scan on push, KMS encryption, lifecycle (untagged after 7 days, keep the last 50). Output `image_registry` is the value of `DAG_FACTORY_IMAGE_REGISTRY` / `global.imageRegistry`.

## Notes

- Promotion dev → prod copies an immutable tag by digest into the prod repositories.
- Image list = the images of `ci/components.toml` = RUNTIME_CONTRACT.md §8 (`make -C ci test-unit` compares them).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `images` | Image names (docs/component-contract.md, RUNTIME_CONTRACT.md §8); one ECR repository <project>-<env>/<image> each. | `list(string)` | `see variables.tf` |
| `keep_tagged_images` | Tagged images kept per repository (older ones expire). | `number` | `50` |
| `untagged_expiry_days` | Days before untagged images (e.g. replaced build cache layers) expire. | `number` | `7` |
| `force_delete` | Delete repositories that still contain images on destroy (dev only). | `bool` | `false` |
| `pull_principal_arns` | Extra principals (e.g. another account's node role) allowed to pull. Same-account roles use IAM instead. | `list(string)` | `[]` |

## Outputs

| Name | Description |
|------|-------------|
| `registry` | Registry host: <account>.dkr.ecr.<region>.amazonaws.com (docker login target). |
| `image_registry` | Image prefix for global.imageRegistry / DAG_FACTORY_IMAGE_REGISTRY: <registry>/<project>-<env>. |
| `repository_urls` | Repository URL per image name. |
| `repository_arns` | Repository ARN per image name. |
<!-- END_TF_DOCS -->
