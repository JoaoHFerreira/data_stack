# Module `k8s_secrets`

Copies Secrets Manager / RDS master secrets into the Kubernetes Secrets of RUNTIME_CONTRACT.md §5 (`db-*` in their namespaces, `db-*-admin`, `airflow-metadata`, `airflow-webserver-secret`, `metabase-appdb`) with ephemeral reads and `data_wo`: values never in state.

## Notes

- `strict_json=false` only in unit tests (ephemeral resources cannot be mocked).
- Bump `revision` to copy the values again: write-only data is only sent when it changes.
- Needs the database `metabase` on the platform instance (create it once).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `secret_arns` | Secrets Manager ARN per Kubernetes Secret name with JSON keys to copy (secrets module output secret_arns, generated ones only). | `map(string)` | `required` |
| `namespaces` | Namespaces per Secret name (RUNTIME_CONTRACT.md §5). Names not listed go to the default_namespace. | `map(list(string))` | `see variables.tf` |
| `default_namespace` | Namespace of Secrets without an entry in namespaces. | `string` | `data-pipelines` |
| `rds_master_secret_arns` | RDS-managed master secret ARN per instance (databases output master_secret_arns). | `map(string)` | `required` |
| `admin_secrets` | Instance → Kubernetes Secret with its master credentials (used only by the db-bootstrap Job). | `map(string)` | `see variables.tf` |
| `platform_db` | Application database instance for Airflow (database airflow) and Metabase (database metabase). | `object(...)` | `null` |
| `metabase_database` | Database name of Metabase's application DB on the platform instance. | `string` | `metabase` |
| `revision` | Bump to re-copy every value (write-only data is only re-sent when this changes). | `number` | `1` |
| `namespaces_ready` | Any value that is known only once the namespaces exist (platform output runtime_id): orders this module after pipeline-runtime. | `string` | `required` |
| `labels` | Labels on every Secret. | `map(string)` | `see variables.tf` |
| `strict_json` | Fail when a secret value is not JSON. Set to false ONLY in unit tests: terraform test cannot mock ephemeral resources (their values are random there). | `bool` | `true` |

## Outputs

| Name | Description |
|------|-------------|
| `secrets` | Kubernetes Secrets created, as <namespace>/<name>. |
| `ready` | Changes when the Secrets are (re)created: pass to platform's secrets_ready. |
<!-- END_TF_DOCS -->
