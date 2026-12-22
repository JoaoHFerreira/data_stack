# Module `lake`

The S3 lake of RUNTIME_CONTRACT.md §4: ONE bucket `<project>-<env>-lake-<suffix>` with one top-level prefix per layer (`raw`, `bronze`, `silver`, `gold`, `_cdc`, `_runs`, plus `quarantine`, `quality` and `airflow-logs`), SSE-KMS with a rotating CMK and S3 Bucket Key, versioning, public access block, ACLs disabled, a bucket policy denying non-TLS, TLS < 1.2 and foreign KMS keys, lifecycle rules per prefix, and server access logging into a separate SSE-S3 logs bucket.

## Notes

- Why one bucket with prefixes: it is the contract every chart and processor reads (`LAKE_BUCKET` + layer URIs); least privilege is enforced per prefix in IAM (iam_workloads), lifecycle per prefix filter; one KMS/policy baseline. A layer can still move to its own bucket via `lake.layers.<layer>.uri` in the charts.
- `silver/`, `gold/` (Delta), `quality/` (rule results), `_cdc/` (checkpoints) and `_runs/` (run records) never expire.
- Names and ARNs are computed from inputs, so policies are known at plan time and testable.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `prefixes` | Top-level prefixes of the lake bucket (k8s/RUNTIME_CONTRACT.md §4: raw, bronze, silver, gold, _cdc, _runs; plus quarantine, quality and airflow-logs) with their lifecycle. null disables a rule: transition_to_ia_days         current objects → STANDARD_IA (>= 30) transition_to_glacier_ir_days current objects → GLACIER_IR (> transition_to_ia_days) expiration_days               delete current objects (quarantine, logs) noncurrent_expiration_days    delete overwritten / deleted versions sooner than var.noncurrent_expiration_days (the bucket-wide default) | `map(...)` | `see variables.tf` |
| `noncurrent_expiration_days` | Bucket-wide: days an overwritten or deleted object version is kept (versioning is always on). | `number` | `30` |
| `abort_multipart_days` | Bucket-wide: days after which incomplete multipart uploads are aborted. | `number` | `7` |
| `bucket_suffix` | Suffix that makes the bucket names globally unique. null (default): 8 hex characters derived from the account ID and region (stable, does not reveal the account ID). "": no suffix (the bucket is then exactly <project>-<env>-lake). | `string` | `null` |
| `force_destroy` | Allow destroying the buckets with objects in them (dev only; keep false in prod). | `bool` | `false` |
| `kms_deletion_window_days` | Waiting period before the lake KMS key is deleted after a destroy. | `number` | `30` |
| `access_log_retention_days` | Days the S3 server access logs are kept. | `number` | `365` |
| `kms_admin_principal_arns` | Extra IAM principals allowed to administer (not use) the lake KMS key. The account root is always an administrator. | `list(string)` | `[]` |

## Outputs

| Name | Description |
|------|-------------|
| `bucket_name` | Name of the lake bucket (LAKE_BUCKET in the lake-config ConfigMap). |
| `bucket_arn` | ARN of the lake bucket (computed from the name, known at plan time). |
| `uris` | s3:// URI per prefix, e.g. { bronze = "s3://data-stack-dev-lake-1a2b3c4d/bronze", ... }. |
| `prefixes` | Top-level prefixes of the lake bucket. |
| `kms_key_arn` | ARN of the KMS key that encrypts the lake bucket. |
| `kms_alias` | Alias of the lake KMS key. |
| `access_logs_bucket` | Name of the bucket receiving S3 server access logs. |
<!-- END_TF_DOCS -->
