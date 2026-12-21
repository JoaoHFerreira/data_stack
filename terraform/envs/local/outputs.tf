output "cluster_name" {
  description = "kind load docker-image <image> --name <this>."
  value       = module.cluster.name
}

output "kubeconfig_path" {
  description = "kubeconfig of the cluster."
  value       = module.cluster.kubeconfig_path
}

output "releases" {
  description = "Installed releases."
  value       = module.platform.releases
}
