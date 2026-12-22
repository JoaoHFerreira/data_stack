# Module `aws_stack`

Composition of the AWS environment: network → eks → lake / registry / kafka → iam_workloads / databases / secrets → platform + k8s_secrets. Wrapped unchanged by envs/aws-dev and envs/aws-prod (only tfvars differ).

## Notes

- `enable_platform=false` for the very first apply (the cluster must exist before the helm/kubernetes providers can connect).
- Gives the bootstrap CI roles EKS access entries (apply: cluster admin, plan: admin view).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `vpc_cidr` | VPC CIDR. | `string` | `10.40.0.0/16` |
| `az_count` | Availability zones. | `number` | `3` |
| `single_nat_gateway` | One NAT gateway (dev) or one per AZ (prod). | `bool` | `true` |
| `kubernetes_version` | EKS version. | `string` | `1.34` |
| `node_groups` | EKS managed node groups (null: the eks module defaults, system + spot batch). | `any` | `null` |
| `endpoint_public_access_cidrs` | CIDRs allowed on the public EKS endpoint ([] = private only). | `list(string)` | `[]` |
| `cluster_admin_arns` | IAM principals (people, break-glass roles) with cluster-admin access. | `list(string)` | `[]` |
| `grant_ci_cluster_access` | Give the GitHub Actions roles of envs/bootstrap cluster access (apply: cluster admin, plan: admin view). | `bool` | `true` |
| `db_instances` | RDS instances (null: databases module defaults commerce/operations/platform). | `any` | `null` |
| `db_multi_az` | Multi-AZ for every RDS instance. | `bool` | `false` |
| `db_instance_class` | Instance class for the OLTP sources (null: module default). | `string` | `null` |
| `deletion_protection` | Deletion protection for EKS and RDS, and no force-destroy of buckets/repositories (prod). | `bool` | `false` |
| `kafka_mode` | strimzi \| msk_serverless \| msk_provisioned. | `string` | `strimzi` |
| `image_tag` | Tag of our images deployed by the charts (null: the tag in each chart's values-aws.yaml). | `string` | `null` |
| `enable_platform` | Install the k8s charts and Secrets. false for the first apply (cluster first), see README. | `bool` | `true` |
| `releases` | Releases to install (platform module). | `any` | `{}` |
| `release_overrides` | Extra values per release (platform module). | `any` | `{}` |
| `charts_dir` | k8s charts directory (null: <repo>/k8s/charts). | `string` | `null` |
| `image_tags` | Per-image tag overrides, e.g. { cdc-applier = "1.2.0" } (release tags <component>/vX.Y.Z). Falls back to image_tag. | `map(string)` | `{}` |

## Outputs

| Name | Description |
|------|-------------|
| `cluster_name` | EKS cluster name. |
| `cluster_endpoint` | EKS API endpoint (provider configuration). |
| `cluster_ca_certificate` | EKS CA (base64). |
| `lake_bucket` | Lake bucket (LAKE_BUCKET). |
| `lake_uris` | s3:// URI per lake prefix. |
| `image_registry` | DAG_FACTORY_IMAGE_REGISTRY / global.imageRegistry. |
| `role_arns` | IRSA role ARN per runtime service account. |
| `database_endpoints` | RDS endpoint per source. |
| `kafka_bootstrap_servers` | Kafka bootstrap servers. |
| `secret_arns` | Secrets Manager ARN per Kubernetes Secret name. |
<!-- END_TF_DOCS -->
