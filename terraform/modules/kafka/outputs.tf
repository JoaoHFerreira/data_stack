output "mode" {
  description = "The selected Kafka mode."
  value       = var.mode
}

output "external" {
  description = "true when Kafka is MSK (kafka chart: external.enabled)."
  value       = local.msk
}

output "bootstrap_servers" {
  description = "Bootstrap servers: in-cluster Strimzi, or the MSK IAM (SASL/TLS 9098) brokers."
  value = (local.serverless ? one(aws_msk_serverless_cluster.this[*].bootstrap_brokers_sasl_iam) :
  local.provisioned ? one(aws_msk_cluster.this[*].bootstrap_brokers_sasl_iam) : var.strimzi_bootstrap)
}

output "security_protocol" {
  description = "KAFKA_SECURITY_PROTOCOL for clients."
  value       = local.msk ? "SASL_SSL" : "PLAINTEXT"
}

output "cluster_arn" {
  description = "MSK cluster ARN (null with strimzi)."
  value       = local.msk ? local.cluster_arn : null
}

output "client_policy_json" {
  description = "IAM policy for Kafka clients on MSK (null with strimzi): attach to cdc-connect and cdc-applier."
  value       = local.client_policy_json
}
