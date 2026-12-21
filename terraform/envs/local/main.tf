# The local environment: kind instead of EKS, MinIO (k8s minio chart) instead of S3, the
# same platform module and the same charts as AWS (values-local.yaml).

module "cluster" {
  source = "../../modules/local_cluster"

  name            = var.cluster_name
  workers         = var.workers
  repo_root       = var.mount_repository ? abspath("${path.root}/../../..") : null
  kubeconfig_path = var.kubeconfig_path
}

module "platform" {
  source = "../../modules/platform"

  environment = "local"
  target      = "local"

  # RUNTIME_CONTRACT.md §4, local column.
  lake = {
    bucket     = "lake"
    region     = "us-east-1"
    endpoint   = "http://minio.lake.svc.cluster.local:9000"
    allow_http = true
    url_style  = "path"
  }

  image_registry    = ""
  image_tag         = var.image_tag
  releases          = var.releases
  release_overrides = var.release_overrides
}
