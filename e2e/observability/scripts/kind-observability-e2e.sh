#!/usr/bin/env bash
# make test-integration: prove that the observability chart works in a cluster and that alerts arrive.
# On a new kind cluster it installs the source databases, the lake, CDC (../cdc/scripts/install-cdc.sh),
# Airflow and the observability chart. It checks that a healthy platform is read, shown and silent
# (src/observability_e2e/health.py), breaks a pipeline, an applier and a connector, waits for exactly
# their three alerts, repairs all three and waits until no alert is left. KEEP_CLUSTER=1 keeps the cluster.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_NAME=kind-observability-e2e
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/../scripts/kind-lib.sh"
# The pipeline whose image is here already, because CDC uses it. It reads and writes the lake.
DAG=commerce__cdc_maintenance
# The checks on live tables (quality/), which read while the appliers write.
CHECKS=commerce__live_checks
APPLIER=sales-commerce
CONNECTOR=cdc-operations-operations-mysql
RUN_TIMEOUT="${RUN_TIMEOUT:-600}"
ALERT_TIMEOUT="${ALERT_TIMEOUT:-600}"

checks() { uv run --quiet --frozen --project "$HERE" observability-e2e "$@"; }
airflow_sql() { kubectl -n airflow exec airflow-metadata-db-0 -- psql -U airflow -d airflow -tAc "$1"; }
airflow_cli() { kubectl -n airflow exec deploy/airflow-scheduler -c scheduler -- airflow "$@" >/dev/null; }

diagnose() {
  local pod namespace resource
  section "DAG runs"; airflow_sql "SELECT dag_id, run_id, state FROM dag_run WHERE dag_id IN ('$DAG', '$CHECKS')" >&2
  section "tasks"
  airflow_sql "SELECT dag_id, run_id, task_id, state, try_number, start_date, end_date FROM task_instance
               WHERE dag_id IN ('$DAG', '$CHECKS') ORDER BY start_date" >&2
  section "DAG import errors"; airflow_sql "SELECT filename, stacktrace FROM import_error" >&2
  for pod in $(kubectl -n airflow get pods -l component=worker -o name); do
    section "log of $pod"; kubectl -n airflow logs --tail=80 "$pod" >&2
  done
  for resource in kafkaconnect kafkaconnector; do
    section "status of $resource"
    kubectl -n cdc get "$resource" -o jsonpath='{range .items[*]}{.metadata.name}{": "}{.status}{"\n"}{end}' >&2
  done
  section "what the chart made"
  kubectl get prometheus,alertmanager,podmonitor,prometheusrule,networkpolicy --all-namespaces >&2
  for namespace in observability cdc; do
    for pod in $(kubectl -n "$namespace" get pods -o name); do
      section "log of $pod"; kubectl -n "$namespace" logs --all-containers --prefix --tail=60 "$pod" >&2
    done
  done
  section "log of the Airflow exporter"; kubectl -n airflow logs deploy/airflow-exporter --tail=60 >&2
}

dag_is_registered() { [[ "$(airflow_sql "SELECT is_active FROM dag WHERE dag_id = '$1'")" == t ]]; }

# wait_for_run STATE RUN_ID [DAG]: a run of the DAG ends in STATE. RUN_ID is a SQL LIKE pattern.
wait_for_run() {
  local deadline=$((SECONDS + RUN_TIMEOUT)) state previous="" dag="${3:-$DAG}"
  while ((SECONDS < deadline)); do
    state="$(airflow_sql "SELECT state FROM dag_run WHERE dag_id = '$dag' AND run_id LIKE '$2' ORDER BY id LIMIT 1")" \
      || state="$previous"
    if [[ "$state" != "$previous" ]]; then log "run $2 of $dag: $state"; previous="$state"; fi
    case "$state" in
      "$1") return ;;
      success | failed) die "run $2 of $dag is '$state', expected '$1'" ;;
    esac
    sleep 5
  done
  die "run $2 of $dag is not '$1' after ${RUN_TIMEOUT}s"
}

render_rules() { helm template observability "$CHARTS/observability" --show-only templates/alerts.yaml "$@"; }
# set_lake_key KEY: the password with which new pods of the namespace cdc open the lake
set_lake_key() {
  kubectl -n cdc patch secret lake-s3-credentials --type merge \
    --patch "{\"stringData\": {\"AWS_SECRET_ACCESS_KEY\": \"$1\"}}" >/dev/null
}
set_connector_state() {
  kubectl -n cdc patch kafkaconnector "$CONNECTOR" --type merge --patch "{\"spec\": {\"state\": \"$1\"}}" >/dev/null
}

# Before the cluster, because it takes a second: the test must play the rules that people install.
render_rules >"$WORKDIR/default-rules.yaml"
render_rules -f "$HERE/values-observability.yaml" >"$WORKDIR/rules.yaml"
checks same-rules "$WORKDIR/default-rules.yaml" "$WORKDIR/rules.yaml" --values "$HERE/values-observability.yaml" \
  || die "the test would not test the rules of the chart"

start_cluster "${KIND_CLUSTER:-data-stack-observability-e2e}"
load_image oltp-simulator oltp-simulator oltp_simulator
load_image quality-checks quality quality
install_sources
KIND_CLUSTER="$CLUSTER" "$HERE/../cdc/scripts/install-cdc.sh"
log "installing airflow"
helm install airflow "$CHARTS/airflow" -n airflow -f "$CHARTS/airflow/values-local.yaml" \
  -f "$HERE/../values-airflow.yaml" --wait --timeout 12m >/dev/null

# The commands of the chart's README.
log "switching on the metrics of Kafka Connect and the appliers, and installing observability"
helm upgrade kafka "$CHARTS/kafka" -n cdc --reuse-values --set connect.metrics.enabled=true >/dev/null
helm upgrade cdc-applier "$CHARTS/cdc-applier" -n cdc --reuse-values --set metrics.enabled=true >/dev/null
helm install observability "$CHARTS/observability" -n observability -f "$CHARTS/observability/values-local.yaml" \
  -f "$HERE/values-observability.yaml" --wait --timeout 10m >/dev/null
# Helm does not wait for what the operator makes of the Prometheus and Alertmanager objects.
kubectl -n observability wait prometheus/observability-prometheus alertmanager/observability-alertmanager \
  --for=condition=Available --timeout=300s >/dev/null || die "Prometheus or Alertmanager does not start"

wait_until 300 "Airflow to register $DAG" dag_is_registered "$DAG"
log "unpausing $DAG: its daily run starts at once"
airflow_cli dags unpause "$DAG"
wait_for_run success 'scheduled__%'
log "unpausing $CHECKS: it is green only when it could read every table and store the results"
wait_until 300 "Airflow to register $CHECKS" dag_is_registered "$CHECKS"
airflow_cli dags unpause "$CHECKS"
wait_for_run success 'scheduled__%' "$CHECKS"

forward observability observability-prometheus 39090 9090
forward observability observability-alertmanager 39093 9093
forward observability grafana 33000 80
export PROMETHEUS_URL=http://127.0.0.1:39090 ALERTMANAGER_URL=http://127.0.0.1:39093 GRAFANA_URL=http://127.0.0.1:33000
GRAFANA_PASSWORD="$(secret observability grafana admin-password)"
export GRAFANA_PASSWORD
log "checking the healthy platform"
checks healthy --rules "$WORKDIR/rules.yaml" || die "the healthy platform does not look healthy"

# All at once: Airflow repeats the failed task after some minutes, and the other alerts wait as long.
log "breaking the lake password of $DAG, the applier $APPLIER and the connector $CONNECTOR"
lake_key="$(secret cdc lake-s3-credentials AWS_SECRET_ACCESS_KEY)"
set_lake_key not-the-password
airflow_cli dags trigger "$DAG" --run-id broken
kubectl -n cdc scale deployment "cdc-applier-$APPLIER" --replicas=0 >/dev/null
set_connector_state stopped
checks fires --timeout "$ALERT_TIMEOUT" "PipelineFailed:dag_id=$DAG" "CdcApplierDown:applier=$APPLIER" \
  "CdcConnectorDown:connector=$CONNECTOR" || die "the alerts did not arrive as they should"
wait_for_run failed broken

log "repairing them"
set_lake_key "$lake_key"
kubectl -n cdc scale deployment "cdc-applier-$APPLIER" --replicas=1 >/dev/null
set_connector_state running
airflow_cli dags trigger "$DAG" --run-id repaired
wait_for_run success repaired
checks quiet --timeout "$ALERT_TIMEOUT" || die "the alerts did not end after the repair"
log "OBSERVABILITY E2E OK"
