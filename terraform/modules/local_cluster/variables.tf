variable "name" {
  description = "kind cluster name (k8s/kind/cluster.yaml uses data-stack)."
  type        = string
  default     = "data-stack"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,30}$", var.name))
    error_message = "name must be a short lowercase DNS label."
  }
}

variable "node_image" {
  description = "kindest/node image, pinned by digest (same as k8s/kind/cluster.yaml)."
  type        = string
  default     = "kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a"
}

variable "workers" {
  description = "Number of worker nodes (0: everything on the control plane, the k8s smoke-test shape)."
  type        = number
  default     = 0

  validation {
    condition     = var.workers >= 0 && var.workers <= 3
    error_message = "workers must be 0-3."
  }
}

variable "repo_root" {
  description = "Absolute path of the repository, mounted read-only at /data-stack (Airflow localDags). null: not mounted."
  type        = string
  default     = null
}

variable "kubeconfig_path" {
  description = "Where the provider writes the cluster's kubeconfig. null: the provider default (~/.kube/config merge)."
  type        = string
  default     = null
}
