# Module `platform`

helm_release of the k8s/ charts from their local paths in the contract install order (runtime → minio (local) → oltp (no wait) → kafka → cdc-applier → airflow → trino (local, optional) → metabase → observability), with `values-<target>.yaml` plus Terraform-computed values: IRSA role ARNs, lake bucket/region/endpoint, ECR registry, image tag, RDS hosts, MSK brokers; rewrites the cdc-applier job specs to the environment's bucket and brokers.

## Notes

- Run `make -C k8s deps` first (airflow, kafka, observability and the library chart dependency).
- Uses only the helm provider; the AWS-only Secrets are in k8s_secrets.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `target` | local (kind + MinIO) or aws (EKS + S3): selects values-<target>.yaml of each chart. | `string` | `required` |
| `charts_dir` | Directory of the k8s/ charts. Run `make -C k8s deps` first (airflow, kafka and observability have upstream dependencies). | `string` | `null` |
| `releases` | Which releases to install (install order of k8s/README.md is enforced with depends_on). minio and trino are forced off on aws; trino is off unless asked for. | `object(...)` | `{}` |
| `image_registry` | global.imageRegistry / DAG_FACTORY_IMAGE_REGISTRY: "" locally (kind load), the ECR prefix in AWS. | `string` | `see variables.tf` |
| `image_tag` | Tag of our images (oltp-simulator, cdc-applier, cdc-connect-strimzi). null: the tag in the chart's values-<target>.yaml. | `string` | `null` |
| `lake` | Lake settings for lake-config (RUNTIME_CONTRACT.md §4). endpoint/allow_http/url_style only locally. | `object(...)` | `required` |
| `role_arns` | IRSA role ARN per service account key (iam_workloads output role_arns; empty locally). | `map(string)` | `{}` |
| `databases` | External database hosts (aws: RDS endpoints) for the oltp-simulator chart; null locally (StatefulSets). | `object(...)` | `null` |
| `kafka` | External Kafka (MSK): bootstrap servers and protocol; null = Strimzi in the cluster. | `object(...)` | `null` |
| `release_overrides` | Extra values per release (runtime, minio, oltp, kafka, cdc-applier, airflow, trino, metabase, observability), merged last. | `any` | `{}` |
| `wait` | Wait for releases to become ready (oltp-simulator never waits: its hook Jobs are the gate). | `bool` | `true` |
| `timeout_seconds` | Helm timeout per release. | `number` | `900` |
| `secrets_ready` | k8s_secrets output ready (aws): releases that read db-*/airflow/metabase Secrets wait for it. "none" locally (charts create their own). | `string` | `none` |
| `image_tags` | Per-image tag overrides, e.g. { cdc-applier = "1.2.0" } (release tags <component>/vX.Y.Z). Falls back to image_tag. | `map(string)` | `{}` |

## Outputs

| Name | Description |
|------|-------------|
| `releases` | Installed releases: name → namespace. |
| `computed_values` | Terraform-computed values per release (review and tests). |
| `runtime_id` | ID of the pipeline-runtime release: known once the namespaces exist (k8s_secrets namespaces_ready). |
<!-- END_TF_DOCS -->
