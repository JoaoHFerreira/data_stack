#!/usr/bin/env bash
# Add CDC to a kind cluster that already runs pipeline-runtime, minio and oltp-simulator:
# Kafka, Kafka Connect with its two connectors, and the applier. Used by kind-cdc-e2e.sh, and
# on its own for any other cluster:
#   KIND_CLUSTER=data-stack e2e/cdc/scripts/install-cdc.sh
# It builds and loads the two images it needs, uses the current KUBECONFIG, and returns when
# the connectors run. The chart values are the ones of values-local.yaml.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_NAME=install-cdc
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/../scripts/kind-lib.sh"
CLUSTER="${KIND_CLUSTER:-data-stack}"

# wait_ready KIND NAME_OR_FLAG SECONDS: the Strimzi operator reports the resource as Ready
wait_ready() {
  log "waiting for $1 $2"
  kubectl -n cdc wait "$1" "$2" --for=condition=Ready --timeout="$3s" >/dev/null || die "$1 $2 is not ready"
}

load_image cdc-connect-strimzi cdc cdc image-strimzi
load_image cdc-applier cdc cdc image-applier
log_free_disk

log "installing kafka"
helm upgrade --install kafka "$CHARTS/kafka" -n cdc -f "$CHARTS/kafka/values-local.yaml" --wait --timeout 10m >/dev/null
wait_ready kafka cdc 600
wait_ready kafkaconnect cdc 600
wait_ready kafkaconnector --all 300

log "installing cdc-applier"
helm upgrade --install cdc-applier "$CHARTS/cdc-applier" -n cdc -f "$CHARTS/cdc-applier/values-local.yaml" \
  --wait --timeout 5m >/dev/null
log "CDC is installed"
