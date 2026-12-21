mock_provider "kind" {}
mock_provider "helm" {}

run "local_stack_shape" {
  command = apply

  assert {
    condition     = output.releases == { runtime = "default", minio = "lake", oltp = "sources" }
    error_message = "default local releases: runtime, MinIO, OLTP sources"
  }

  assert {
    condition     = module.platform.computed_values.runtime.lake.endpoint == "http://minio.lake.svc.cluster.local:9000"
    error_message = "lake-config points at MinIO"
  }
}
