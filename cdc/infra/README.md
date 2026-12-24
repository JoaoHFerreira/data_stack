# cdc/infra: local Kafka + Kafka Connect (Debezium)

A local stack for development and the integration tests, plus the `cdc-connect` image.
In Kubernetes Strimzi runs Connect with the same plugins (`cdc-connect-strimzi`, below); see the
"Deployment requirements" section of [../README.md](../README.md).

| Service | Image | Port (host network) | Heap | Profile |
|---------|-------|---------------------|------|---------|
| `kafka` | `apache/kafka:4.4.0`, KRaft single node (broker + controller) | 19092 (client), 19093 (controller) | 512m | default |
| `connect` | `cdc-connect:dev` (built from `connect/Dockerfile`) | 18083 (REST) | 512m | default |
| `kafka-ui` | `kafbat/kafka-ui:v1.5.1` | 18080 | 256m | `ui` |
| `applier` | `cdc-applier:dev` (continuous mode) | none | n/a | `applier` |

The ports are deliberately not the defaults (9092 / 8083 / 8080), so the stack can run
next to other Kafka or Airflow instances on the same machine.

## Use

```bash
cd cdc
make image-connect image-applier
make infra-up       # kafka + connect, waits until both are healthy
docker compose -f infra/docker-compose.yml --profile ui up -d kafka-ui
APPLIER_JOB=$PWD/applier/examples/local-postgres.yaml APPLIER_LAKE_DIR=/tmp/cdc-lake \
  docker compose -f infra/docker-compose.yml --profile applier up -d applier
make infra-down     # stops everything and deletes the Kafka volume
```

Overridable variables: `KAFKA_PORT`, `KAFKA_CONTROLLER_PORT`, `CONNECT_PORT`,
`KAFKA_UI_PORT`, `KAFKA_HEAP_OPTS`, `CONNECT_HEAP_OPTS`, `KAFKA_CLUSTER_ID`,
`KAFKA_ADVERTISED_HOST`, `IMAGE_PREFIX` (e.g. `ghcr.io/org/`), `IMAGE_TAG`,
`CDC_PG_PASSWORD`, `CDC_MYSQL_PASSWORD` (default `test`: the local test databases), `KAFKA_VERSION`, `KAFKA_UI_VERSION`,
`APPLIER_JOB` and `APPLIER_LAKE_DIR` (above). The integration tests follow another port only with the variables in
[../AGENTS.md](../AGENTS.md#commands-run-from-cdc).

Kafka settings worth knowing: `auto.create.topics.enable=false` (topics come from the
connectors' `topic.creation.*` and from Connect itself), RF 1, 7-day retention,
`group.initial.rebalance.delay.ms=0`.

## The cdc-connect image

`connect/Dockerfile`: `apache/kafka:4.4.0` (Java 25) + the Debezium 3.8.0.Final Postgres
and MySQL plugin archives from Maven Central, verified by SHA-256 at build time
(`connect/fetch-plugin.sh`, with retries and a mirror).
Debezium's own images live on quay.io, which some networks block;
this image depends only on Docker Hub and Maven Central.

`connect/entrypoint.sh` writes `connect-distributed.properties` from defaults plus every
`CONNECT_*` variable (`CONNECT_OFFSET_FLUSH_INTERVAL_MS` → `offset.flush.interval.ms`;
`__` → `_`, `___` → `-`). It logs the result with secret-looking values masked, then
starts the worker. Config providers:
- `env`: `${env:CDC_…}`, limited to names that start with `CDC_`;
- `file`: `${file:/path:key}`, for mounted Kubernetes secrets.

Logging is log4j2 to stdout (`connect/log4j2.yaml`). Extra CA certificates (for database
TLS) can be mounted under `/certificates` with `USE_SYSTEM_CA_CERTS=1`.

The Strimzi operator only runs images built on its own Kafka image, so Kubernetes gets another one:
`make image-strimzi` builds `cdc-connect-strimzi` from the same Dockerfile (stage `strimzi`), with the same
verified plugins in `/opt/kafka/plugins`. Strimzi configures the worker, so the entrypoint above is not in it.
Cruise Control, a tool of the base image that balances brokers, is taken out: nothing here starts it, and it brings an older Kafka.
CI builds, scans and publishes it with `cdc-connect` and `cdc-applier` (`make image`), and
[e2e/cdc](../../e2e/cdc/README.md) runs it in a cluster, built by the same target.
`STRIMZI_KAFKA_IMAGE` must carry the operator's version (`k8s/charts/kafka/Chart.yaml`).

The build arguments `MAVEN_REPO` and `MAVEN_MIRROR` name other places for the plugin archives; the checksum stays the
same.

Build: `make image-connect` (context is `cdc/`, see `../.dockerignore`). A version bump:
change the ARGs, then `make plugin-checksums` prints the new SHA-256s.
