output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "EKS API endpoint (provider configuration)."
  value       = module.eks.cluster_endpoint
}

output "cluster_ca_certificate" {
  description = "EKS CA (base64)."
  value       = module.eks.cluster_ca_certificate
}

output "lake_bucket" {
  description = "Lake bucket (LAKE_BUCKET)."
  value       = module.lake.bucket_name
}

output "lake_uris" {
  description = "s3:// URI per lake prefix."
  value       = module.lake.uris
}

output "image_registry" {
  description = "DAG_FACTORY_IMAGE_REGISTRY / global.imageRegistry."
  value       = module.registry.image_registry
}

output "role_arns" {
  description = "IRSA role ARN per runtime service account."
  value       = module.iam_workloads.role_arns
}

output "database_endpoints" {
  description = "RDS endpoint per source."
  value       = module.databases.endpoints
}

output "kafka_bootstrap_servers" {
  description = "Kafka bootstrap servers."
  value       = module.kafka.bootstrap_servers
}

output "secret_arns" {
  description = "Secrets Manager ARN per Kubernetes Secret name."
  value       = module.secrets.secret_arns
}
