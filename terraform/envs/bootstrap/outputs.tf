output "state_bucket" {
  description = "Put this in envs/aws-*/backend.hcl (bucket)."
  value       = module.state.bucket
}

output "state_kms_key_arn" {
  description = "Put this in envs/aws-*/backend.hcl (kms_key_id)."
  value       = module.state.kms_key_arn
}

output "ci_role_arns" {
  description = "GitHub Actions role ARNs per environment: { dev = { plan, apply, ecr_push }, ... } (repository variables for the workflows)."
  value = merge(
    { (local.first) = module.github_oidc_first.role_arns },
    { for e, m in module.github_oidc : e => m.role_arns },
  )
}
