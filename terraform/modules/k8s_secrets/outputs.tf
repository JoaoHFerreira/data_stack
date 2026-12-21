output "secrets" {
  description = "Kubernetes Secrets created, as <namespace>/<name>."
  value = sort(concat(keys(kubernetes_secret_v1.app), keys(kubernetes_secret_v1.admin),
    [for s in kubernetes_secret_v1.airflow_metadata : "airflow/airflow-metadata"],
  [for s in kubernetes_secret_v1.metabase_appdb : "bi/metabase-appdb"]))
}

output "ready" {
  description = "Changes when the Secrets are (re)created: pass to platform's secrets_ready."
  value       = sha1(join(",", concat([for s in kubernetes_secret_v1.app : s.id], [for s in kubernetes_secret_v1.admin : s.id], kubernetes_secret_v1.airflow_metadata[*].id)))
}
