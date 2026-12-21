output "endpoints" {
  description = "Host name per instance (oltp-simulator chart: postgres/mysql.external.host)."
  value       = { for k, d in aws_db_instance.this : k => d.address }
}

output "ports" {
  description = "Port per instance."
  value       = { for k, d in aws_db_instance.this : k => d.port }
}

output "databases" {
  description = "Database name per instance."
  value       = { for k, i in var.instances : k => i.database }
}

output "engines" {
  description = "Engine per instance."
  value       = { for k, i in var.instances : k => i.engine }
}

output "master_usernames" {
  description = "Master user per instance."
  value       = { for k, d in aws_db_instance.this : k => d.username }
}

output "master_secret_arns" {
  description = "Secrets Manager ARN of the RDS-managed master credentials per instance (JSON: username, password)."
  value       = { for k, d in aws_db_instance.this : k => d.master_user_secret[0].secret_arn }
}

output "kms_key_arn" {
  description = "KMS key of the RDS storage and master secrets."
  value       = aws_kms_key.rds.arn
}

output "parameters" {
  description = "Parameter group settings per instance (for review and tests)."
  value       = { for k, p in local.params : k => { for n, v in p : n => v.value } }
}
