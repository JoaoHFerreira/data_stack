#!/usr/bin/env bash
# Start a distributed Kafka Connect worker configured from environment variables.
#
# Every CONNECT_<NAME> variable becomes the worker property <name>: lower case, "_" -> ".",
# "__" -> "_", "___" -> "-" (the convention of the Confluent images), e.g.
#   CONNECT_BOOTSTRAP_SERVERS=kafka:9092          -> bootstrap.servers=kafka:9092
#   CONNECT_OFFSET_FLUSH_INTERVAL_MS=10000        -> offset.flush.interval.ms=10000
# Variables override the defaults below. Secrets for connector configs are NOT worker
# properties: pass them as CDC_* variables and reference them from the connector config
# as ${env:CDC_...} (EnvVarConfigProvider, restricted to names starting with CDC_).
set -euo pipefail

props="${CONNECT_PROPERTIES_FILE:-/tmp/connect-distributed.properties}"

cat > "$props" <<'EOF'
# ---- defaults (overridden by CONNECT_* environment variables, appended below) ----
bootstrap.servers=localhost:9092
group.id=cdc-connect
config.storage.topic=_cdc-connect-configs
offset.storage.topic=_cdc-connect-offsets
status.storage.topic=_cdc-connect-status
# -1 = broker default (default.replication.factor); set 3 in production clusters
config.storage.replication.factor=-1
offset.storage.replication.factor=-1
status.storage.replication.factor=-1
offset.storage.partitions=25
status.storage.partitions=5
key.converter=org.apache.kafka.connect.json.JsonConverter
value.converter=org.apache.kafka.connect.json.JsonConverter
key.converter.schemas.enable=true
value.converter.schemas.enable=true
# how often source offsets (LSN / binlog position) are committed: bounds the replay after a crash
offset.flush.interval.ms=10000
offset.flush.timeout.ms=10000
listeners=http://0.0.0.0:8083
plugin.path=/opt/kafka/plugins
topic.creation.enable=true
connector.client.config.override.policy=All
config.providers=env,file
config.providers.env.class=org.apache.kafka.common.config.provider.EnvVarConfigProvider
config.providers.env.param.allowlist.pattern=^CDC_.*
config.providers.file.class=org.apache.kafka.common.config.provider.FileConfigProvider
# ---- from the environment ----
EOF

while IFS='=' read -r name _; do
  case "$name" in
    CONNECT_PROPERTIES_FILE) continue ;;
    CONNECT_*) ;;
    *) continue ;;
  esac
  key="${name#CONNECT_}"
  key="${key,,}"
  key="${key//___/-}"
  key="${key//__/@}"
  key="${key//_/.}"
  key="${key//@/_}"
  value="${!name}"
  value="${value//\\/\\\\}"   # backslash is the escape character of .properties files
  printf '%s=%s\n' "$key" "$value" >> "$props"
done < <(env)

echo "===> Kafka Connect worker properties ($props):" >&2
grep -vE '^(#|$)' "$props" | grep -viE '(password|secret|sasl\.jaas)' >&2 || true

exec /opt/kafka/bin/connect-distributed.sh "$props"
