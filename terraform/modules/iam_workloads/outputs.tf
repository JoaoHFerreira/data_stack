output "role_arns" {
  description = "IRSA role ARN per workload key (bronze-runner, silver-runner, ..., airflow): the values of serviceAccounts.<key>.roleArn."
  value       = { for k, m in module.role : k => m.arn }
}

output "role_names" {
  description = "IRSA role name per workload key."
  value       = { for k, m in module.role : k => m.name }
}

output "policies" {
  description = "Inline policy JSON per workload key (for review and tests)."
  value       = local.policies
}

output "trust_policies" {
  description = "Trust policy JSON per workload key (for review and tests)."
  value       = { for k, m in module.role : k => m.trust_policy }
}
