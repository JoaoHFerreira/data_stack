output "registry" {
  description = "Registry host: <account>.dkr.ecr.<region>.amazonaws.com (docker login target)."
  value       = local.registry
}

output "image_registry" {
  description = "Image prefix for global.imageRegistry / DAG_FACTORY_IMAGE_REGISTRY: <registry>/<project>-<env>."
  value       = "${local.registry}/${local.prefix}"
}

output "repository_urls" {
  description = "Repository URL per image name."
  value       = { for k, r in aws_ecr_repository.this : k => r.repository_url }
}

output "repository_arns" {
  description = "Repository ARN per image name."
  value       = { for k, r in aws_ecr_repository.this : k => r.arn }
}
