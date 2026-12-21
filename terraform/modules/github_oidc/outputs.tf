output "role_arns" {
  description = "Role ARN per purpose: plan, apply, ecr_push (GitHub: aws-actions/configure-aws-credentials role-to-assume)."
  value       = { for k, r in aws_iam_role.this : k => r.arn }
}

output "role_names" {
  description = "Role name per purpose: <project>-<env>-gha-terraform-plan / -gha-terraform-apply / -gha-ecr-push."
  value       = local.role_names
}

output "oidc_provider_arn" {
  description = "ARN of the GitHub OIDC provider."
  value       = local.provider_arn
}

output "trust_policies" {
  description = "Trust policy JSON per role (review and tests)."
  value       = { for k, r in aws_iam_role.this : k => r.assume_role_policy }
}

output "policies" {
  description = "Inline policy JSON per role (review and tests)."
  value       = local.policies
}
