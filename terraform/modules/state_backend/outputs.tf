output "bucket" {
  description = "State bucket name (backend \"s3\" bucket)."
  value       = aws_s3_bucket.state.bucket
}

output "bucket_arn" {
  description = "State bucket ARN."
  value       = local.arn
}

output "kms_key_arn" {
  description = "KMS key of the state bucket (backend \"s3\" kms_key_id)."
  value       = aws_kms_key.state.arn
}
