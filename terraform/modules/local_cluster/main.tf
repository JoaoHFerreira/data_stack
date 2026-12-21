# Local equivalent of the EKS cluster: kind, same Kubernetes minor version as the default
# EKS version, a containerd registry config_path so a local registry can be added.
resource "kind_cluster" "this" {
  name            = var.name
  node_image      = var.node_image
  wait_for_ready  = true
  kubeconfig_path = var.kubeconfig_path

  kind_config {
    kind        = "Cluster"
    api_version = "kind.x-k8s.io/v1alpha4"

    containerd_config_patches = [
      <<-TOML
      [plugins."io.containerd.grpc.v1.cri".registry]
        config_path = "/etc/containerd/certs.d"
      TOML
    ]

    node {
      role   = "control-plane"
      labels = { "data-stack.io/pool" = "system" }

      dynamic "extra_mounts" {
        for_each = var.repo_root == null ? [] : [var.repo_root]
        content {
          host_path      = extra_mounts.value
          container_path = "/data-stack"
          read_only      = true
        }
      }
    }

    dynamic "node" {
      for_each = range(var.workers)
      content {
        role   = "worker"
        labels = { "data-stack.io/pool" = "batch" }

        dynamic "extra_mounts" {
          for_each = var.repo_root == null ? [] : [var.repo_root]
          content {
            host_path      = extra_mounts.value
            container_path = "/data-stack"
            read_only      = true
          }
        }
      }
    }
  }
}
