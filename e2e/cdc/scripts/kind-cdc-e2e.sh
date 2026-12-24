#!/usr/bin/env bash
# make test-integration: prove that CDC works in a cluster, with our charts and real tables.
# On a new kind cluster it installs the seeded source databases and the lake, then Kafka,
# Debezium and the applier (install-cdc.sh), changes rows in both databases, reloads a table,
# and compares silver with the sources (src/cdc_e2e/scenario.py). Then it runs the two parts of the
# demo that need CDC: a change to follow, and the observability chart. On failure it prints the
# state of every link of the chain. KEEP_CLUSTER=1 keeps the cluster.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_NAME=kind-cdc-e2e
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/../scripts/kind-lib.sh"
CDC_TIMEOUT="${CDC_TIMEOUT:-300}"
# The local ports of the three forwards. The defaults are the ones people know; the unit test gives free ones, as the
# demo does with its ports, so that a program on this machine that uses a default cannot make the unit test fail.
CDC_COMMERCE_PORT="${CDC_COMMERCE_PORT:-25432}"
CDC_OPERATIONS_PORT="${CDC_OPERATIONS_PORT:-23306}"
CDC_LAKE_PORT="${CDC_LAKE_PORT:-29000}"

commerce_sql() { kubectl -n sources exec commerce-postgres-0 -- psql -U postgres -d commerce -c "$1"; }

# In the order the data flows: the last section that looks right is just before the problem.
diagnose() {
  local pod resource
  section "source jobs"
  for pod in $(kubectl -n sources get pods --field-selector status.phase!=Running -o name); do
    section "log of $pod"; kubectl -n sources logs --tail=60 "$pod" >&2
  done
  section "replication slots"
  commerce_sql "SELECT slot_name, active, wal_status, confirmed_flush_lsn, pg_current_wal_lsn() FROM pg_replication_slots" >&2
  section "publication"
  commerce_sql "SELECT schemaname, tablename FROM pg_publication_tables WHERE pubname = 'dbz_commerce'" >&2
  section "signals"; commerce_sql "SELECT * FROM public.debezium_signal" >&2
  for resource in kafka kafkanodepool kafkaconnect kafkaconnector; do
    section "status of $resource"
    kubectl -n cdc get "$resource" -o jsonpath='{range .items[*]}{.metadata.name}{": "}{.status}{"\n"}{end}' >&2
  done
  section "topics and their end offsets"
  kubectl -n cdc exec cdc-dual-0 -c kafka -- env KAFKA_HEAP_OPTS=-Xmx96m \
    /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server localhost:9092 >&2
  for pod in $(kubectl -n cdc get pods -o name); do
    section "log of $pod"; kubectl -n cdc logs --all-containers --prefix --tail=120 "$pod" >&2
    # Only a container that restarted has a previous log.
    kubectl -n cdc logs --previous --tail=60 "$pod" 2>/dev/null >&2
  done
}

start_cluster "${KIND_CLUSTER:-data-stack-cdc-e2e}"
load_image oltp-simulator oltp-simulator oltp_simulator
install_sources
KIND_CLUSTER="$CLUSTER" "$HERE/scripts/install-cdc.sh"

# The test reads the job files the chart deployed: they name the tables and their silver paths.
kubectl -n cdc get configmap cdc-applier-jobs -o yaml >"$WORKDIR/applier-jobs.yaml"

forward sources commerce-postgres "$CDC_COMMERCE_PORT" 5432
forward sources operations-mysql "$CDC_OPERATIONS_PORT" 3306
forward lake minio "$CDC_LAKE_PORT" 9000
log "changing the sources and comparing silver with them"
COMMERCE_PORT="$CDC_COMMERCE_PORT" COMMERCE_PASSWORD="$(secret sources db-commerce-oltp password)" \
  OPERATIONS_PORT="$CDC_OPERATIONS_PORT" OPERATIONS_PASSWORD="$(secret sources db-operations-oltp password)" \
  AWS_ENDPOINT_URL="http://127.0.0.1:$CDC_LAKE_PORT" AWS_ALLOW_HTTP=true AWS_REGION=us-east-1 \
  AWS_ACCESS_KEY_ID="$(secret cdc lake-s3-credentials AWS_ACCESS_KEY_ID)" \
  AWS_SECRET_ACCESS_KEY="$(secret cdc lake-s3-credentials AWS_SECRET_ACCESS_KEY)" \
  uv run --quiet --frozen --project "$HERE" cdc-e2e "$WORKDIR/applier-jobs.yaml" --timeout "$CDC_TIMEOUT" \
  || die "silver does not follow the sources"

# The applier resumes where it stopped, so a crash would not show in the data.
restarts="$(kubectl -n cdc get pods -l app.kubernetes.io/name=cdc-applier \
  -o jsonpath='{range .items[*]}{.metadata.name}={.status.containerStatuses[0].restartCount} {end}')"
log "applier restarts: $restarts"
[[ ! "$restarts" =~ =[1-9] ]] || die "an applier restarted"

# The two steps of the demo that need CDC, on the cluster of this test (docs/demo.md).
DEMO_HOME="$WORKDIR" "$HERE/../demo/demo.sh" change-order || die "the change of the demo did not arrive"
"$HERE/scripts/install-observability.sh" || die "observability does not work"
log "CDC E2E OK"
