#!/usr/bin/env bash
# make test-integration: run the pipeline commerce__lake_daily for real and check its data.
# On a new kind cluster it builds and loads the images of the pipeline, installs
# pipeline-runtime, minio, oltp-simulator (seeded, no workload) and airflow, unpauses the DAG,
# waits for the run Airflow schedules, and compares bronze, silver and gold with the source tables.
# Then it installs trino and metabase, and compares what SQL on the lake answers, and what the dashboard
# shows, with the source tables.
# On failure it prints task states, events and logs. KEEP_CLUSTER=1 keeps the cluster.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_NAME=kind-e2e
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/scripts/kind-lib.sh"
DAG=commerce__lake_daily
DAG_TIMEOUT="${DAG_TIMEOUT:-1200}"
IN_BI=0  # 1 once something is installed in the namespace bi

checks() { uv run --quiet --frozen --project "$HERE" pipeline-e2e "$@"; }
airflow_sql() { kubectl -n airflow exec airflow-metadata-db-0 -- psql -U airflow -d airflow -tAc "$1"; }
# Read with SQL: each Airflow CLI call is a second interpreter in the scheduler's memory limit.
task_states() {
  airflow_sql "SELECT string_agg(task_id || '=' || coalesce(state, 'waiting'), ' ' ORDER BY task_id)
               FROM task_instance WHERE dag_id = '$DAG'"
}

diagnose() {
  section "DAG runs"; airflow_sql "SELECT run_id, state FROM dag_run WHERE dag_id = '$DAG'" >&2
  section "tasks"
  airflow_sql "SELECT task_id, state, try_number, start_date, end_date FROM task_instance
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

dag_is_registered() { [[ "$(airflow_sql "SELECT is_active FROM dag WHERE dag_id = '$DAG'")" == t ]]; }

wait_for_run() {
  local deadline=$((SECONDS + DAG_TIMEOUT)) states previous="" run
  while ((SECONDS < deadline)); do
    run="$(airflow_sql "SELECT state FROM dag_run WHERE dag_id = '$DAG' ORDER BY id LIMIT 1")" || run=""
    states="$(task_states)" || states="$previous"
    if [[ "$states" != "$previous" ]]; then log "$states"; previous="$states"; fi
    # A retry could turn the run green and hide the failure of the first attempt.
    if [[ "$states" == *=failed* || "$states" == *=up_for_retry* ]]; then die "a task of $DAG failed"; fi
    case "$run" in
      success) return ;;
      failed) die "$DAG failed" ;;
    esac
    sleep 10
  done
  die "$DAG did not finish in ${DAG_TIMEOUT}s"
}

checks images >"$WORKDIR/images"
start_cluster "${KIND_CLUSTER:-data-stack-e2e}"
load_image oltp-simulator oltp-simulator oltp_simulator
while read -r image component folder <&3; do
  load_image "$image" "$component" "$folder"
done 3<"$WORKDIR/images"
log_free_disk

install_sources
log "installing airflow"
helm install airflow "$CHARTS/airflow" -n airflow -f "$CHARTS/airflow/values-local.yaml" \
  -f "$HERE/values-airflow.yaml" --wait --timeout 12m >/dev/null

wait_until 300 "Airflow to register $DAG" dag_is_registered
# Unpausing makes the scheduler start the latest daily run. `dags trigger` would add a second
# run, which rewrites the lake while it is being checked.
log "unpausing $DAG"
kubectl -n airflow exec deploy/airflow-scheduler -c scheduler -- airflow dags unpause "$DAG" >/dev/null
wait_for_run
log "$DAG succeeded; comparing the lake with the sources"

forward sources commerce-postgres 15432 5432
forward sources operations-mysql 13306 3306
forward lake minio 19000 9000
COMMERCE_PASSWORD="$(secret data-pipelines db-commerce-bronze-reader password)"
OPERATIONS_PASSWORD="$(secret data-pipelines db-operations-bronze-reader password)"
export COMMERCE_PORT=15432 COMMERCE_PASSWORD OPERATIONS_PORT=13306 OPERATIONS_PASSWORD
AWS_ENDPOINT_URL_S3=http://127.0.0.1:19000 LAKE_BUCKET=lake \
  AWS_ACCESS_KEY_ID="$(secret data-pipelines lake-s3-credentials AWS_ACCESS_KEY_ID)" \
  AWS_SECRET_ACCESS_KEY="$(secret data-pipelines lake-s3-credentials AWS_SECRET_ACCESS_KEY)" \
  checks check-lake || die "the lake does not match the sources"

# The processor images of a finished run only take disk that the images below need. On a laptop they stay.
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
  docker exec "$CLUSTER-control-plane" crictl rmi --prune >/dev/null || log "could not remove the unused images"
  log "disk after removing the unused images: $(df -h --output=avail / | tail -n 1 | tr -d ' ') free"
fi
log "installing trino"
IN_BI=1
helm install trino "$CHARTS/trino" -n bi -f "$CHARTS/trino/values-local.yaml" --wait --timeout 10m >/dev/null
# An upgrade registers again, on tables that exist and files that are there.
helm upgrade trino "$CHARTS/trino" -n bi -f "$CHARTS/trino/values-local.yaml" --wait --timeout 5m >/dev/null
registered="$(kubectl -n bi logs job/catalog-register)"
log "$registered"
[[ "$registered" == *'"unreadable": {}'* ]] || die "Trino cannot read a gold file with its definition"
if [[ "$registered" =~ created|replaced|dropped ]]; then die "registering twice changed the tables"; fi
forward bi trino 18080 8080
TRINO_PORT=18080 checks check-trino || die "Trino does not give the numbers of the sources"

log "installing metabase"
metabase=("$CHARTS/metabase" -n bi -f "$CHARTS/metabase/values-local.yaml" --set gold.enabled=true)
helm install metabase "${metabase[@]}" --wait --timeout 12m >/dev/null
# An upgrade must find the same administrator, connection and dashboard.
helm upgrade metabase "${metabase[@]}" --wait --timeout 5m >/dev/null
published="$(kubectl -n bi logs job/metabase-dashboards)"
log "$published"
[[ "$published" == *'"failing": {}'* ]] || die "a card of the dashboard gives an error"
if [[ "$published" =~ \"(created|removed)\" ]]; then die "publishing twice made or removed something"; fi
forward bi metabase 13000 80
METABASE_PORT=13000 METABASE_EMAIL="$(secret bi metabase-admin email)" \
  METABASE_PASSWORD="$(secret bi metabase-admin password)" \
  checks check-metabase || die "the dashboard does not show the numbers of the sources"
log "E2E OK"
