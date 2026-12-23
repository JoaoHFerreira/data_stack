# Module `secrets`

Secrets Manager entries `<project>/<env>/<k8s secret>`: generated `db-<source>-<user>` (oltp, bronze_reader, debezium) and `airflow-webserver-secret`, written with ephemeral passwords through write-only attributes (never in plan/state), plus the empty secrets listed in `placeholders`, which an operator fills.

## Notes

- Rotate by bumping `rotation` here and `revision` in [k8s_secrets](../k8s_secrets); then the oltp-simulator
  db-bootstrap Job must update the DB users (upgrade its release).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `db_users` | Application users per source (RUNTIME_CONTRACT.md §5): Secret db-<source>-<user with dashes>, keys username/password. The db-bootstrap Job of the oltp-simulator chart creates them in the databases. | `map(list(string))` | `see variables.tf` |
| `generated` | Other generated secrets: name → key. airflow-webserver-secret is the Airflow chart's webserver secret key. | `map(string)` | `see variables.tf` |
| `placeholders` | Secrets created empty, whose value an operator sets out of band (aws secretsmanager put-secret-value). | `list(string)` | `[]` |
| `rotation` | Bump to write new generated values (write-only attributes are only re-sent when this changes). | `number` | `1` |
| `recovery_window_days` | Recovery window of deleted secrets (0 = immediate, dev only). | `number` | `7` |

## Outputs

| Name | Description |
|------|-------------|
| `secret_arns` | Secrets Manager ARN per Kubernetes Secret name (db-commerce-debezium, airflow-webserver-secret, ...). |
| `db_secret_names` | Names of the generated db-<source>-<user> secrets. |
| `generated_secret_names` | Names of the other generated secrets (with a value). |
| `kms_key_arn` | KMS key of the application secrets (readers need kms:Decrypt). |
<!-- END_TF_DOCS -->
