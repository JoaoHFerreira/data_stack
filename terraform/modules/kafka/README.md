# Module `kafka`

Kafka switch: `strimzi` (default; nothing created, the k8s `kafka` chart runs Kafka in the cluster), `msk_serverless` or `msk_provisioned` (IAM auth on 9098, TLS, KMS, logs) plus the client IAM policy for cdc-connect/cdc-applier.

## Notes

- With MSK the Connect image needs the aws-msk-iam-auth jar and SASL/IAM client config (cdc/).

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `mode` | strimzi (default: Kafka in the cluster via the k8s kafka chart, nothing created here), msk_serverless or msk_provisioned. | `string` | `strimzi` |
| `vpc_id` | VPC for MSK (unused with strimzi). | `string` | `null` |
| `subnet_ids` | Private subnets for MSK brokers (one per AZ). | `list(string)` | `[]` |
| `allowed_security_group_ids` | Security groups allowed to reach the brokers (the EKS cluster SG). | `list(string)` | `[]` |
| `kafka_version` | Kafka version for msk_provisioned. | `string` | `3.9.x` |
| `broker_instance_type` | Broker instance type for msk_provisioned. | `string` | `kafka.m7g.large` |
| `broker_volume_gb` | EBS volume per broker for msk_provisioned. | `number` | `100` |
| `strimzi_bootstrap` | Bootstrap of the in-cluster Kafka (RUNTIME_CONTRACT.md §6). | `string` | `see variables.tf` |

## Outputs

| Name | Description |
|------|-------------|
| `mode` | The selected Kafka mode. |
| `external` | true when Kafka is MSK (kafka chart: external.enabled). |
| `bootstrap_servers` | Bootstrap servers: in-cluster Strimzi, or the MSK IAM (SASL/TLS 9098) brokers. |
| `security_protocol` | KAFKA_SECURITY_PROTOCOL for clients. |
| `cluster_arn` | MSK cluster ARN (null with strimzi). |
| `client_policy_json` | IAM policy for Kafka clients on MSK (null with strimzi): attach to cdc-connect and cdc-applier. |
<!-- END_TF_DOCS -->
