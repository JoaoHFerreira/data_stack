# kafka chart

CDC transport (RUNTIME_CONTRACT.md section 6): Strimzi operator 1.4.0 (subchart `strimzi`, API `kafka.strimzi.io/v1`), Kafka 4.4.0 `cdc` in KRaft with KafkaNodePools, KafkaConnect `cdc` with the Debezium 3.8.0 Postgres/MySQL plugins (Strimzi `build` from Maven Central, or a prebuilt Strimzi-based image), one KafkaConnector per instance of `cdc/connectors/instances` rendered from `cdc/connectors/templates` exactly like `cdcctl render`, optional KafkaTopics, and the `kafka-config` ConfigMap. With MSK, `external.enabled` skips the Kafka CRs.

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
make -C cdc image-strimzi && kind load docker-image cdc-connect-strimzi:dev --name data-stack
make -C k8s deps && helm install kafka k8s/charts/kafka -n cdc -f k8s/charts/kafka/values-local.yaml --wait --timeout 15m
```

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (EKS; Terraform adds computed values),
[values.schema.json](values.schema.json) (unknown top-level keys are rejected).
The values tables are in [k8s/README.md](../../README.md#values-reference).

## Templates

- `templates/_connectors.tpl`: .env parser + connector renderer (defaults < instance < vars; {{VAR}} resolution; config.* overrides)
- `templates/kafka.yaml`: KafkaNodePool(s) + Kafka `cdc` (listeners 9092/9093 with networkPolicyPeers)
- `templates/connect.yaml`: KafkaConnect `cdc` (build or image, env config provider, DB password env)
- `templates/connectors.yaml`: KafkaConnector per `connectors.items`
- `templates/topics.yaml`: extra KafkaTopics
- `templates/kafka-config.yaml`: `kafka-config` in cdc and data-pipelines
- `files/connect-metrics.yml`: which JMX numbers of Connect and Debezium become metrics (`connect.metrics.enabled`)
- `files/connectors/`: copy of cdc/connectors/{templates,instances} (make sync-connectors)

## Notes

KafkaConnector names replace `_` by `-` (Kubernetes names), e.g. `cdc-sales-commerce-pg` for cdcctl's `cdc-sales-commerce_pg`; Strimzi uses the resource name as connector name. The `cdc-connect` image (apache/kafka base) does not work with Strimzi: use `cdc-connect-strimzi` (`make -C cdc image-strimzi`; local and aws) or `connect.build`. CI publishes it with our other images; `global.imageRegistry` and `connect.image.tag` choose it, and Terraform sets both. Strimzi images live on quay.io.

`connect.metrics.enabled` serves the state and the lag of the connectors on port 9404, for the
[observability chart](../observability/README.md).

## Tests

```bash
make -C k8s test-unit     # includes tests/*_test.yaml of this chart
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=kafka VALUES=local
make -C e2e/cdc test-integration     # installs it on kind with the databases and the applier (e2e/cdc/README.md)
```
