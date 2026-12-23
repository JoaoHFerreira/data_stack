# AGENTS.md — k8s/charts/kafka

CDC transport (RUNTIME_CONTRACT.md section 6): Strimzi operator 1.4.0 (subchart `strimzi`, API `kafka.strimzi.io/v1`), Kafka 4.4.0 `cdc` in KRaft with KafkaNodePools, KafkaConnect `cdc` with the Debezium 3.8.0 Postgres/MySQL plugins (Strimzi `build` from Maven Central, or a prebuilt Strimzi-based image), one KafkaConnector per instance of `cdc/connectors/instances` rendered from `cdc/connectors/templates` exactly like `cdcctl render`, optional KafkaTopics, and the `kafka-config` ConfigMap. With MSK, `external.enabled` skips the Kafka CRs.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/_connectors.tpl` — .env parser + connector renderer (defaults < instance < vars; {{VAR}} resolution; config.* overrides)
- `templates/kafka.yaml` — KafkaNodePool(s) + Kafka `cdc` (listeners 9092/9093 with networkPolicyPeers)
- `templates/connect.yaml` — KafkaConnect `cdc` (build or image, env config provider, DB password env)
- `templates/connectors.yaml` — KafkaConnector per `connectors.items`
- `templates/topics.yaml` — extra KafkaTopics
- `templates/kafka-config.yaml` — `kafka-config` in cdc and data-pipelines
- `files/connect-metrics.yml` — rules of the JMX exporter (`connect.metrics.enabled`); names used by `../observability`
- `files/connectors/` — copy of cdc/connectors/{templates,instances} (make sync-connectors)
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/kafka
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.
- A connector that is added or removed changes `cdc.connectors` in `../observability/values.yaml` too.

## Gotchas

- `connectors.items[].vars` win over the instance file. The chart sets the host, the user and, for `commerce`, the
  publication `dbz_commerce` there, which the simulator creates: the file in `cdc/connectors/instances` has the values
  for a laptop.
- The chart refuses to render an unknown instance, an empty required variable, JSON that is broken after the
  replacement, and a Connect image without a tag.

KafkaConnector names replace `_` by `-` (Kubernetes names), e.g. `cdc-sales-commerce-pg` for cdcctl's `cdc-sales-commerce_pg`; Strimzi uses the resource name as connector name. The `cdc-connect` image (apache/kafka base) does not work with Strimzi: use `cdc-connect-strimzi` (`make -C cdc image-strimzi`; local and aws) or `connect.build`. `connect.image` has the same shape as `image` in our other charts, but its tag is required: `ds.image` would fall back to the appVersion, which here is Kafka's version, not a tag of ours. Strimzi images live on quay.io. A Strimzi or Kafka version bump also changes the ARGs of `cdc/infra/connect/Dockerfile` (a unit test of `e2e/cdc` compares them).
