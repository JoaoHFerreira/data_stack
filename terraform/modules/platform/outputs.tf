output "releases" {
  description = "Installed releases: name → namespace."
  value = merge(
    { runtime = helm_release.runtime.namespace },
    { for r in concat(helm_release.minio, helm_release.oltp, helm_release.kafka, helm_release.cdc_applier, helm_release.airflow, helm_release.trino, helm_release.metabase, helm_release.observability) : r.name => r.namespace },
  )
}

output "computed_values" {
  description = "Terraform-computed values per release (review and tests)."
  value       = local.computed
}

output "runtime_id" {
  description = "ID of the pipeline-runtime release: known once the namespaces exist (k8s_secrets namespaces_ready)."
  value       = "${helm_release.runtime.id}/${helm_release.runtime.metadata.revision}"
}
