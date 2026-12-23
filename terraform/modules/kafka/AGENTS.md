# AGENTS.md: terraform/modules/kafka

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- With `mode = "strimzi"` this module makes nothing: Kafka is the chart [kafka](../../../k8s/charts/kafka).
- The policy for clients covers topics `cdc.*` and `_cdc*` and groups `cdc-*`. A topic or group with another name is
  refused by MSK, although it works with Strimzi.

## Gotchas

- With MSK the Connect image needs the jar `aws-msk-iam-auth` and the client settings for SASL/IAM. Neither is in
  `cdc/`, so the two MSK modes create a cluster that our images cannot use yet.
- `msk_provisioned` has one broker per subnet.
