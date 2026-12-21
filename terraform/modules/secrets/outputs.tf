output "secret_arns" {
  description = "Secrets Manager ARN per Kubernetes Secret name (db-commerce-debezium, airflow-webserver-secret, kaggle-credentials, ...)."
  value       = { for k, s in aws_secretsmanager_secret.this : k => s.arn }
}

output "db_secret_names" {
  description = "Names of the generated db-<source>-<user> secrets."
  value       = sort(keys(local.db_secrets))
}

output "generated_secret_names" {
  description = "Names of the other generated secrets (with a value)."
  value       = sort(keys(var.generated))
}

output "kms_key_arn" {
  description = "KMS key of the application secrets (readers need kms:Decrypt)."
  value       = aws_kms_key.secrets.arn
}
