output "bucket_name" {
  description = "Name of the lake bucket (LAKE_BUCKET in the lake-config ConfigMap)."
  value       = aws_s3_bucket.lake.bucket
}

output "bucket_arn" {
  description = "ARN of the lake bucket (computed from the name, known at plan time)."
  value       = local.bucket_arn
}

output "uris" {
  description = "s3:// URI per prefix, e.g. { bronze = \"s3://data-stack-dev-lake-1a2b3c4d/bronze\", ... }."
  value       = { for k, _ in var.prefixes : k => "s3://${local.bucket_name}/${k}" }
}

output "prefixes" {
  description = "Top-level prefixes of the lake bucket."
  value       = sort(keys(var.prefixes))
}

output "kms_key_arn" {
  description = "ARN of the KMS key that encrypts the lake bucket."
  value       = aws_kms_key.lake.arn
}

output "kms_alias" {
  description = "Alias of the lake KMS key."
  value       = aws_kms_alias.lake.name
}

output "access_logs_bucket" {
  description = "Name of the bucket receiving S3 server access logs."
  value       = aws_s3_bucket.access_logs.bucket
}
