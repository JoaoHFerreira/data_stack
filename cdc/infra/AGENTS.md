# AGENTS.md: cdc/infra

Human docs: [README.md](README.md). Parent: [../AGENTS.md](../AGENTS.md).

## Files

- `docker-compose.yml`: project `cdc`, every service `network_mode: host`. Kafka 19092/19093,
  Connect 18083, UI 18080 (profile `ui`), applier (profile `applier`). Volume `kafka-data`.
- `connect/Dockerfile`: `apache/kafka` + Debezium plugins (`connect/fetch-plugin.sh`, SHA-256 pinned, with retries and a mirror of Maven Central). Context = `cdc/`.
  Its stage `strimzi` is the image `cdc-connect-strimzi` (`make image-strimzi`, part of `make image`, base on quay.io); the default stage stays last.
- `connect/entrypoint.sh`: `CONNECT_*` env → worker properties, then `connect-distributed.sh`.
- `connect/log4j2.yaml`: stdout only.

## Commands

```bash
make -C cdc image-connect infra-up      # build + start (waits for healthchecks)
docker logs -f cdc-connect
curl -s localhost:18083/connector-plugins | python3 -m json.tool
make -C cdc infra-down          # removes containers + volume
bash -n cdc/infra/connect/entrypoint.sh   # part of make lint
```

## Invariants

- Heaps ≤ 512m for Kafka and Connect (the machine is shared). Override with `KAFKA_HEAP_OPTS` / `CONNECT_HEAP_OPTS`.
- Non-default ports only; do not move them to 9092/8083/8080.
- `auto.create.topics.enable=false`: anything that needs a topic creates it explicitly
  (Connect internal topics, `topic.creation.*` in the templates, the MySQL schema history).
- No secrets baked in: the compose `test` defaults are for the local test DBs only.
- The image must stay registry-agnostic (compose uses `${IMAGE_PREFIX}cdc-connect:${IMAGE_TAG}`).
- `EnvVarConfigProvider` allowlist stays `^CDC_.*`: do not expose the whole environment to connector configs.

## Gotchas

- The base image of the stage `strimzi` holds Cruise Control with a Kafka of its own, older than `KAFKA_VERSION`: a finding of the scan in
  `/opt/cruise-control` says nothing about the Kafka that runs. The stage removes the folder. To use Cruise Control, give it an image of its own.
- quay.io is blocked here: `make image` stops at `image-strimzi`, its last image, and `make test-integration` does not
  need it. CI builds it. Do not switch the base to `quay.io/debezium/connect`.
- busybox `wget` has no CA option, but it honours `SSL_CERT_FILE`: the build secret `ca` is passed that way behind a
  TLS-inspecting proxy. Maven Central rate-limits CI with HTTP 429 or with a page in place of the file, so a wrong
  checksum is retried, never accepted.
- `CLUSTER_ID` is fixed (`Y2RjLWxvY2FsLWthZmthMQ`), so the volume can be reused. After a
  `down -v` the cluster is new: connectors and their offsets are gone, but replication
  slots in the source DBs are not.
- The integration suite starts this compose file itself when :19092/:18083 are not
  reachable, and stops it at the end unless `CDC_KEEP_INFRA=1`.
