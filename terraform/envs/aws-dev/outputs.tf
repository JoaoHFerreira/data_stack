output "cluster_name" {
  description = "aws eks update-kubeconfig --name <this>."
  value       = module.stack.cluster_name
}

output "image_registry" {
  description = "ECR prefix for make image IMAGE_REGISTRY=<this>."
  value       = module.stack.image_registry
}

output "lake_bucket" {
  description = "Lake bucket."
  value       = module.stack.lake_bucket
}

output "role_arns" {
  description = "IRSA roles per service account."
  value       = module.stack.role_arns
}

output "database_endpoints" {
  description = "RDS endpoints."
  value       = module.stack.database_endpoints
}
