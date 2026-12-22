#!/usr/bin/env bash
# Add the observability chart to a kind cluster that already runs CDC (install-cdc.sh), and wait until
# the dashboards have data. Used by kind-cdc-e2e.sh and by the demo, and on its own for any other
# cluster: it uses the current KUBECONFIG. Without Airflow the pipelines are not watched
# and their dashboard is not installed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_NAME=install-observability
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/../scripts/kind-lib.sh"
# shellcheck disable=SC2046 # one argument per background port-forward
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "${WORKDIR:?}"' EXIT

# has_data QUERY: Prometheus answers it with at least one series
has_data() {
  [[ "$(curl -fsS --get "http://127.0.0.1:$PROMETHEUS_PORT/api/v1/query" --data-urlencode "query=$1")" == *'"metric":'* ]]
}
dashboards() {
  curl -fsS --user "admin:$(secret observability grafana admin-password)" \
    "http://127.0.0.1:$GRAFANA_PORT/api/search?type=dash-db" | tr ',' '\n' | sed -n 's/.*"title":"\([^"]*\)".*/\1/p'
}
has_dashboards() { [[ "$(dashboards | sort | tr '\n' ' ')" == "$1 " ]]; }

log "switching on the metrics of Kafka Connect and the applier"
helm upgrade kafka "$CHARTS/kafka" -n cdc --reuse-values --set connect.metrics.enabled=true --wait --timeout 10m >/dev/null
helm upgrade cdc-applier "$CHARTS/cdc-applier" -n cdc --reuse-values --set metrics.enabled=true --wait --timeout 5m >/dev/null

log "installing observability"
pipelines=false
if [[ "$(release_status airflow airflow)" == deployed ]]; then pipelines=true; fi
release observability observability observability --set "pipelines.enabled=$pipelines" --wait --timeout 10m

forward_to_free_port observability observability-prometheus 9090
PROMETHEUS_PORT="$LOCAL_PORT"
forward_to_free_port observability grafana 80
GRAFANA_PORT="$LOCAL_PORT"
log "waiting for data"
wait_until 300 "the metrics of the applier" has_data cdc_applier_messages_applied_total
wait_until 300 "the metrics of the connectors" has_data debezium_connected
wait_until 300 "the size of the replication slot" has_data postgres_replication_slot_retained_bytes
expected=CDC
if [[ "$pipelines" == true ]]; then
  wait_until 300 "the state of the pipelines" has_data airflow_dag_overdue_seconds
  expected="CDC Pipelines"
fi
wait_until 60 "the dashboards in Grafana: $expected" has_dashboards "$expected"
log "observability is installed"
