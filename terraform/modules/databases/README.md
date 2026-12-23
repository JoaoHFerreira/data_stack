# Module `databases`

RDS instances: `commerce` PostgreSQL 16 (`rds.logical_replication=1`, slots/senders, `rds.force_ssl`), `operations` MySQL 8.0 (`binlog_format=ROW`, `binlog_row_image=FULL`, `gtid-mode=ON`, `enforce_gtid_consistency=ON`, `require_secure_transport`), `platform` PostgreSQL for the Airflow/Metabase application DBs. RDS-managed master passwords in Secrets Manager (never in state), KMS, private subnets, SG ingress only from the EKS cluster SG, backups (binlogs need them), IAM auth, enhanced monitoring.

## Notes

- MySQL binlog retention must be set in SQL after creation: `CALL mysql.rds_set_configuration('binlog retention
  hours', 24);` An operator does it once; nothing here or in the charts does.
- Static parameters (`pending-reboot`) apply at the next reboot.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `vpc_id` | VPC of the databases. | `string` | `required` |
| `subnet_ids` | Isolated database subnets (network module output database_subnet_ids). | `list(string)` | `required` |
| `allowed_security_group_ids` | Security groups allowed to connect (the EKS cluster security group). | `list(string)` | `[]` |
| `instances` | RDS instances keyed by source name (k8s/RUNTIME_CONTRACT.md §5: commerce = Postgres, operations = MySQL; platform = Postgres for the Airflow and Metabase application DBs). The master password is managed by RDS in Secrets Manager (never in Terraform state). | `map(...)` | `see variables.tf` |
| `postgres_version` | Default PostgreSQL major version (RDS picks the latest minor). | `string` | `16` |
| `mysql_version` | Default MySQL version. | `string` | `8.0` |
| `backup_retention_days` | Automated backup retention. MySQL binlogs (CDC) exist only when > 0. | `number` | `7` |
| `deletion_protection` | Deletion protection and final snapshots (prod). | `bool` | `false` |
| `performance_insights` | Enable Performance Insights (not available on the smallest classes). | `bool` | `false` |
| `monitoring_interval` | Enhanced monitoring interval in seconds (0 disables). | `number` | `60` |

## Outputs

| Name | Description |
|------|-------------|
| `endpoints` | Host name per instance (oltp-simulator chart: postgres/mysql.external.host). |
| `ports` | Port per instance. |
| `databases` | Database name per instance. |
| `engines` | Engine per instance. |
| `master_usernames` | Master user per instance. |
| `master_secret_arns` | Secrets Manager ARN of the RDS-managed master credentials per instance (JSON: username, password). |
| `kms_key_arn` | KMS key of the RDS storage and master secrets. |
| `parameters` | Parameter group settings per instance (for review and tests). |
<!-- END_TF_DOCS -->
