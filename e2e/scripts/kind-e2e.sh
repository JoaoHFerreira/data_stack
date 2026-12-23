#!/usr/bin/env bash
# make test-integration: run the pipeline commerce__lake_daily for real and check its data.
# It uses the commands of the demo (demo/demo.sh), so the demo is tested too: `start` creates the
# kind cluster, builds and loads the images, installs the charts and runs the pipeline. Bronze,
# silver, gold and the quality results are compared with the source tables, once with the data of
# the seed and once after `break-row` made a rule reject an order. Then it installs trino and
# metabase, and compares what SQL on the lake answers, and what the dashboard shows, with the source tables.
# Then it starts the server of the data portal next to the cluster and asks it the same.
# In between it asks the portal for tables that no pipeline makes yet, merges what the portal proposes as a person would,
# and compares the tables that Airflow then makes. The cluster reads its pipelines from a copy of the repository, so the
# files of these requests never touch this one.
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
export CLUSTER_FILES="$WORKDIR/repository"
export REQUESTS_PORT="${REQUESTS_PORT:-18101}" REQUESTS_REPOSITORY="$CLUSTER_FILES"
demo() { "$HERE/demo/demo.sh" "$@"; }

diagnose() {
  section "DAG runs"; airflow_sql "SELECT dag_id, run_id, run_type, state FROM dag_run ORDER BY id" >&2
  section "tasks"
  airflow_sql "SELECT dag_id, run_id, task_id, state, try_number, start_date, end_date FROM task_instance
               ORDER BY start_date" >&2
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
  local log
  for log in requests portal; do
    if [[ -f "$WORKDIR/$log.log" ]]; then section "log of the portal ($log)"; tail -n 50 "$WORKDIR/$log.log" >&2; fi
  done
}

# The files of this repository as they are now, also those that are not committed, as a repository of its own.
copy_repository() {
  git init --quiet --initial-branch=main "$CLUSTER_FILES"
  git -C "$CLUSTER_FILES" config user.name "E2E test"
  git -C "$CLUSTER_FILES" config user.email e2e@localhost
  git --git-dir="$CLUSTER_FILES/.git" --work-tree="$ROOT" add --all
  git -C "$CLUSTER_FILES" commit --quiet --no-gpg-sign --message "The files under test"
  git -C "$CLUSTER_FILES" reset --quiet --hard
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
  export TRINO_PORT="$LOCAL_PORT"
  with_sources check-trino || die "Trino does not give the numbers of the sources"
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
  METABASE_PORT="$LOCAL_PORT"
  METABASE_EMAIL="$(secret bi metabase-admin email)"
  METABASE_PASSWORD="$(secret bi metabase-admin password)"
  export METABASE_PORT METABASE_EMAIL METABASE_PASSWORD
  with_sources check-metabase || die "the dashboard does not show the numbers of the sources"
}

# start_portal NAME PORT: the server of the portal, with the settings that are exported, and its log in NAME.log
start_portal() {
  if port_is_open "$2" 2>/dev/null; then die "port $2 is in use: choose others with PORTAL_PORT and REQUESTS_PORT"; fi
  # Not with the key of the pipeline: it would hide that the one of the portal is missing.
  env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY PORTAL_PORT="$2" \
    uv run --quiet --frozen --directory "$ROOT/portal/server" portal-server >"$WORKDIR/$1.log" 2>&1 &
  TRY_EVERY=1 wait_until 120 "the data portal ($1)" curl --silent --fail "http://127.0.0.1:$2/api/health"
}
use_source_names() {
  local reader
  reader="$(secret sources db-commerce-catalog-reader username)"
  PORTAL_SOURCES="postgres://$reader@127.0.0.1:15432/commerce"
  PORTAL_SOURCES_COMMERCE_PASSWORD="$(secret sources db-commerce-catalog-reader password)"
  reader="$(secret sources db-operations-catalog-reader username)"
  PORTAL_SOURCES+=",mysql://$reader@127.0.0.1:13306/operations"
  PORTAL_SOURCES_OPERATIONS_PASSWORD="$(secret sources db-operations-catalog-reader password)"
  export PORTAL_SOURCES PORTAL_SOURCES_COMMERCE_PASSWORD PORTAL_SOURCES_OPERATIONS_PASSWORD
}

# ask_for WHAT: send the requests, and merge the branches of the portal as a person who agrees. Airflow then finds
# the files where git-sync would bring them.
ask_for() {
  local branch
  checks "request-$1" >"$WORKDIR/branches" || die "the portal did not take the requests for $1"
  while read -r branch; do
    log "merging $branch"
    git -C "$CLUSTER_FILES" merge --quiet --no-edit --no-gpg-sign "$branch" >&2 || die "could not merge $branch"
  done <"$WORKDIR/branches"
}
# The pipelines have the names that the portal gives them.
check_requests() {
  local table gold=commerce__gold_purchases_per_country started_by
  use_source_names
  PORTAL_GIT=yes PORTAL_REPOSITORY="$CLUSTER_FILES" start_portal requests "$REQUESTS_PORT"
  ask_for tables
  ask_for gold
  # Airflow looks for new files every 5 minutes, and then reads them.
  DAG="$gold" wait_until 600 "Airflow to register $gold" dag_is_registered
  # First the one that waits: a table that is written while it is paused does not start it.
  airflow_cli dags unpause "$gold" >/dev/null
  # One at a time: the pods of three pipelines ask for more CPU than the node has left.
  for table in addresses purchase_orders suppliers; do
    [[ -z "$(DAG="$gold" newest_run)" ]] || die "$gold started before $table was there"
    DAG="commerce__$table" wait_until 600 "Airflow to register commerce__$table" dag_is_registered
    DAG="commerce__$table" start_run
    DAG="commerce__$table" wait_for_run "$RUN_ID"
  done
  DAG="$gold" wait_until 120 "the tables to start $gold" run_exists
  DAG="$gold" wait_for_run "$(DAG="$gold" newest_run)"
  started_by="$(airflow_sql "SELECT string_agg(run_type, ' ') FROM dag_run WHERE dag_id = '$gold'")"
  [[ "$started_by" == dataset_triggered ]] || die "$gold must run once, started by its tables. Its runs: $started_by"
  with_sources check-requests || die "the tables are not what was asked for"
}

# The settings of portal/README.md. Every key, user and password is read from what the charts made.
use_portal() {
  PORTAL_PORT="${PORTAL_PORT:-18100}"
  PORTAL_LAKE_URI="s3://$LAKE_BUCKET"
  PORTAL_LAKE_ENDPOINT="$AWS_ENDPOINT_URL_S3"
  PORTAL_LAKE_ACCESS_KEY="$(secret lake minio-reader accessKey)"
  PORTAL_LAKE_SECRET_KEY="$(secret lake minio-reader secretKey)"
  use_source_names
  forward_to_free_port airflow airflow-webserver 8080
  PORTAL_AIRFLOW_URL="http://127.0.0.1:$LOCAL_PORT"
  PORTAL_AIRFLOW_USER="$(secret airflow airflow-portal-reader username)"
  PORTAL_AIRFLOW_PASSWORD="$(secret airflow airflow-portal-reader password)"
  PORTAL_TRINO_URL="http://127.0.0.1:$TRINO_PORT"
  PORTAL_METABASE_URL="http://127.0.0.1:$METABASE_PORT"
  PORTAL_METABASE_API_KEY="$(checks metabase-key)"
  export PORTAL_PORT PORTAL_LAKE_URI PORTAL_LAKE_ENDPOINT PORTAL_LAKE_ACCESS_KEY PORTAL_LAKE_SECRET_KEY \
    PORTAL_AIRFLOW_URL PORTAL_AIRFLOW_USER PORTAL_AIRFLOW_PASSWORD PORTAL_TRINO_URL PORTAL_METABASE_URL PORTAL_METABASE_API_KEY
}

check_portal() {
  local started
  log "starting the server of the data portal"
  use_portal
  start_portal portal "$PORTAL_PORT"
  started="$(airflow_sql "SELECT extract(epoch FROM start_date) FROM dag_run WHERE dag_id = '$DAG'
                          ORDER BY execution_date DESC LIMIT 1")"
  LAST_RUN_STARTED="$started" with_sources check-portal || die "the data portal is not right"
}

copy_repository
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

log "asking the data portal for new tables"
check_requests
log "asking the same in SQL"
check_sql
log "asking the same through the dashboard"
check_dashboard
log "asking the same through the data portal"
check_portal

if [[ "${KEEP_CLUSTER:-0}" != 1 ]]; then
  demo down
  CLUSTER_READY=0
  if cluster_exists "$DEMO_CLUSTER"; then die "demo down left the cluster"; fi
fi
log "E2E OK"
