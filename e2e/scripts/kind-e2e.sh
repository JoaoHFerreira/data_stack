#!/usr/bin/env bash
# make test-integration: run the pipeline commerce__lake_daily for real and check its data.
# It uses the commands of the demo (demo/demo.sh), so the demo is tested too: `start` creates the
# kind cluster, builds and loads the images, installs the charts and runs the pipeline. Bronze,
# silver, gold and the quality results are compared with the source tables, once with the data of
# the seed and once after `break-row` made a rule reject an order. Then it installs trino and
# metabase, and compares what SQL on the lake answers, and what the dashboard shows, with the source tables.
# On failure it prints task states, events and logs. KEEP_CLUSTER=1 keeps the cluster.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_NAME=kind-e2e
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/scripts/kind-lib.sh"
# shellcheck source=e2e/scripts/pipeline-lib.sh
source "$HERE/scripts/pipeline-lib.sh"
IN_BI=0  # 1 once something is installed in the namespace bi

export DAG_TIMEOUT ALLOW_RETRIES
export DEMO_HOME="$WORKDIR/demo" DEMO_CLUSTER="${KIND_CLUSTER:-data-stack-e2e}"
demo() { "$HERE/demo/demo.sh" "$@"; }

diagnose() {
  section "DAG runs"; airflow_sql "SELECT run_id, state FROM dag_run WHERE dag_id = '$DAG'" >&2
  section "tasks"
  airflow_sql "SELECT run_id, task_id, state, try_number, start_date, end_date FROM task_instance
               WHERE dag_id = '$DAG' ORDER BY start_date" >&2
  section "DAG import errors"; airflow_sql "SELECT filename, stacktrace FROM import_error" >&2
  # The task pods also carry the logs of the processor pods, which Airflow deletes.
  local pod
  for pod in $(kubectl -n airflow get pods -l component=worker -o name; kubectl -n data-pipelines get pods -o name); do
    section "log of $pod"
    kubectl -n airflow logs --tail=150 "$pod" >&2 || kubectl -n data-pipelines logs --tail=150 "$pod" >&2
  done
  section "scheduler log"; kubectl -n airflow logs deploy/airflow-scheduler -c scheduler --tail=80 >&2
  if ((IN_BI)); then
    section "log of catalog-register"; kubectl -n bi logs job/catalog-register --tail=50 >&2
    section "log of trino"; kubectl -n bi logs deploy/trino --tail=80 >&2
    section "log of metabase-dashboards"; kubectl -n bi logs job/metabase-dashboards --tail=50 >&2
    section "log of metabase"; kubectl -n bi logs deploy/metabase --tail=80 >&2
  fi
}

# with_sources CHECK: run a check that also reads the source databases
with_sources() {
  COMMERCE_PORT=15432 COMMERCE_PASSWORD="$(secret data-pipelines db-commerce-bronze-reader password)" \
    OPERATIONS_PORT=13306 OPERATIONS_PASSWORD="$(secret data-pipelines db-operations-bronze-reader password)" \
    checks "$1"
}
check_lake() {
  log "comparing the lake with the sources"
  with_sources check-lake || die "the lake does not match the sources"
}

check_sql() {
  # The processor images of a finished run only take disk that the images below need. On a laptop they stay.
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    docker exec "$CLUSTER-control-plane" crictl rmi --prune >/dev/null || log "could not remove the unused images"
    log "disk after removing the unused images: $(df -h --output=avail / | tail -n 1 | tr -d ' ') free"
  fi
  log "installing trino"
  IN_BI=1
  release trino bi trino --wait --timeout 10m
  # An upgrade registers again, on tables that exist and files that are there.
  release trino bi trino --wait --timeout 5m
  local registered
  registered="$(kubectl -n bi logs job/catalog-register)"
  log "$registered"
  [[ "$registered" == *'"unreadable": {}'* ]] || die "Trino cannot read a gold file with its definition"
  if [[ "$registered" =~ created|replaced|dropped ]]; then die "registering twice changed the tables"; fi
  forward_to_free_port bi trino 8080
  TRINO_PORT="$LOCAL_PORT" with_sources check-trino || die "Trino does not give the numbers of the sources"
}

check_dashboard() {
  log "installing metabase"
  release metabase bi metabase --set gold.enabled=true --wait --timeout 12m
  # An upgrade must find the same administrator, connection and dashboard.
  release metabase bi metabase --set gold.enabled=true --wait --timeout 5m
  local published
  published="$(kubectl -n bi logs job/metabase-dashboards)"
  log "$published"
  [[ "$published" == *'"failing": {}'* ]] || die "a card of the dashboard gives an error"
  if [[ "$published" =~ \"(created|removed)\" ]]; then die "publishing twice made or removed something"; fi
  forward_to_free_port bi metabase 80
  METABASE_PORT="$LOCAL_PORT" METABASE_EMAIL="$(secret bi metabase-admin email)" \
    METABASE_PASSWORD="$(secret bi metabase-admin password)" \
    with_sources check-metabase || die "the dashboard does not show the numbers of the sources"
}

use_cluster "$DEMO_CLUSTER" "$DEMO_HOME/kubeconfig"
demo start
CLUSTER_READY=1
forward sources commerce-postgres 15432 5432
forward sources operations-mysql 13306 3306
use_lake
check_lake

log "the same with a row that a rule rejects"
demo source
demo break-row
demo run
check_lake
demo gold
demo quality
demo quarantine

log "starting the demo again must change nothing"
runs="$(airflow_sql "SELECT count(*) FROM dag_run")"
demo start
[[ "$(airflow_sql "SELECT count(*) FROM dag_run")" == "$runs" ]] || die "a second start ran the pipeline again"

log "asking the same in SQL"
check_sql
log "asking the same through the dashboard"
check_dashboard

if [[ "${KEEP_CLUSTER:-0}" != 1 ]]; then
  demo down
  CLUSTER_READY=0
  if cluster_exists "$DEMO_CLUSTER"; then die "demo down left the cluster"; fi
fi
log "E2E OK"
