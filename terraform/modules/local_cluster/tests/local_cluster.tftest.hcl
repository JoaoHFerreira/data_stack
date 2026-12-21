mock_provider "kind" {}

run "defaults_match_the_k8s_kind_config" {
  command = apply

  variables {
    repo_root = "/src/data_stack"
  }

  assert {
    condition     = kind_cluster.this.name == "data-stack" && startswith(kind_cluster.this.node_image, "kindest/node:v1.34.0@sha256:")
    error_message = "cluster data-stack on the pinned kindest/node image"
  }

  assert {
    condition     = length(one(kind_cluster.this.kind_config).node) == 1 && one(one(kind_cluster.this.kind_config).node[0].extra_mounts).container_path == "/data-stack"
    error_message = "one control-plane node with the repository at /data-stack"
  }

  assert {
    condition     = length(regexall("config_path = \"/etc/containerd/certs.d\"", one(one(kind_cluster.this.kind_config).containerd_config_patches))) == 1
    error_message = "containerd must read registry hosts from certs.d (local registry)"
  }
}

run "workers" {
  command = apply
  variables {
    workers = 2
  }

  assert {
    condition     = length(one(kind_cluster.this.kind_config).node) == 3 && length(one(kind_cluster.this.kind_config).node[1].extra_mounts) == 0
    error_message = "control plane + 2 workers, no mounts without repo_root"
  }
}
