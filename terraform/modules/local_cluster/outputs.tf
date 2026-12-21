output "name" {
  description = "Cluster name (kind load docker-image --name <name>)."
  value       = kind_cluster.this.name
}

output "endpoint" {
  description = "API server endpoint."
  value       = kind_cluster.this.endpoint
}

output "client_certificate" {
  description = "Client certificate (PEM)."
  value       = kind_cluster.this.client_certificate
  sensitive   = true
}

output "client_key" {
  description = "Client key (PEM)."
  value       = kind_cluster.this.client_key
  sensitive   = true
}

output "cluster_ca_certificate" {
  description = "Cluster CA (PEM)."
  value       = kind_cluster.this.cluster_ca_certificate
}

output "kubeconfig_path" {
  description = "kubeconfig file of the cluster."
  value       = kind_cluster.this.kubeconfig_path
}
