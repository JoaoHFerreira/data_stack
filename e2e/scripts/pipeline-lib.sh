#!/usr/bin/env bash
# The batch pipeline commerce__lake_daily on a kind cluster: its images, Airflow and its runs.
# Used by kind-e2e.sh and by the demo. Source it after kind-lib.sh, do not run it.
E2E="$ROOT/e2e"
DAG=commerce__lake_daily
DAG_TIMEOUT="${DAG_TIMEOUT:-1200}"
# A retry could turn a run green and hide the failure of the first attempt, so a test does not wait
# for it. The demo does.
ALLOW_RETRIES="${ALLOW_RETRIES:-0}"

checks() { uv run --quiet --frozen --project "$E2E" pipeline-e2e "$@"; }
# The variables with which a program outside the cluster reads the lake, through a port-forward.
use_lake() {
  forward_to_free_port lake minio 9000
  export AWS_ENDPOINT_URL_S3="http://127.0.0.1:$LOCAL_PORT" AWS_ENDPOINT_URL="http://127.0.0.1:$LOCAL_PORT"
  export AWS_ALLOW_HTTP=true AWS_REGION=us-east-1 LAKE_BUCKET=lake
  AWS_ACCESS_KEY_ID="$(secret data-pipelines lake-s3-credentials AWS_ACCESS_KEY_ID)"
  AWS_SECRET_ACCESS_KEY="$(secret data-pipelines lake-s3-credentials AWS_SECRET_ACCESS_KEY)"
  export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
}

# Read with SQL: each Airflow CLI call is a second interpreter in the scheduler's memory limit.
airflow_sql() { kubectl -n airflow exec airflow-metadata-db-0 -- psql -U airflow -d airflow -tAc "$1"; }
airflow_cli() { kubectl -n airflow exec deploy/airflow-scheduler -c scheduler -- airflow "$@"; }
dag_is_registered() { [[ "$(airflow_sql "SELECT is_active FROM dag WHERE dag_id = '$DAG'")" == t ]]; }
newest_run() { airflow_sql "SELECT run_id FROM dag_run WHERE dag_id = '$DAG' ORDER BY id DESC LIMIT 1"; }
run_state() { airflow_sql "SELECT state FROM dag_run WHERE dag_id = '$DAG' AND run_id = '$1'"; }
run_exists() { [[ -n "$(newest_run)" ]]; }

# install_airflow [HELM_ARGS...]
install_airflow() {
  log "installing airflow"
  release airflow airflow airflow -f "$E2E/values-airflow.yaml" "$@" --wait --timeout 12m
  wait_until 300 "Airflow to register $DAG" dag_is_registered
}

# start_run: start the pipeline and put the id of the run in $RUN_ID. A run in progress is followed.
start_run() {
  RUN_ID="$(newest_run)"
  if [[ "$(airflow_sql "SELECT is_paused FROM dag WHERE dag_id = '$DAG'")" == t ]]; then
    log "unpausing $DAG"
    airflow_cli dags unpause "$DAG" >/dev/null
  fi
  if [[ -z "$RUN_ID" ]]; then
    # An unpaused DAG gets its latest daily run at once. `dags trigger` would add a second one.
    wait_until 120 "the first run of $DAG" run_exists
    RUN_ID="$(newest_run)"
  elif [[ "$(run_state "$RUN_ID")" =~ ^(success|failed)$ ]]; then
    RUN_ID="by_hand__$(date -u +%Y%m%dT%H%M%S)"
    log "starting run $RUN_ID of $DAG"
    airflow_cli dags trigger "$DAG" --run-id "$RUN_ID" >/dev/null
  else
    log "following run $RUN_ID, which is in progress"
  fi
}

# "<state of the run>|<tasks that failed>|<progress>"
run_status() {
  local failures="'failed'"
  ((ALLOW_RETRIES)) || failures="'failed', 'up_for_retry'"
  airflow_sql "
    SELECT r.state,
           string_agg(t.task_id, ' ' ORDER BY t.task_id) FILTER (WHERE t.state IN ($failures)),
           count(*) FILTER (WHERE t.state = 'success') || ' of ' || count(*) || ' tasks done; now: '
             || coalesce(string_agg(t.task_id, ' ' ORDER BY t.task_id)
                         FILTER (WHERE t.state IN ('queued', 'running', 'up_for_retry')), '-')
    FROM dag_run r JOIN task_instance t USING (dag_id, run_id)
    WHERE dag_id = '$DAG' AND run_id = '$1' GROUP BY r.state"
}

# wait_for_run RUN_ID
wait_for_run() {
  local deadline=$((SECONDS + DAG_TIMEOUT)) state failed progress previous=""
  while ((SECONDS < deadline)); do
    # One failed kubectl call is not a failed run.
    IFS='|' read -r state failed progress < <(run_status "$1") || true
    if [[ -n "$progress" && "$progress" != "$previous" ]]; then log "$progress"; previous="$progress"; fi
    if [[ -n "$failed" ]]; then die "a task of $DAG failed: $failed"; fi
    case "$state" in
      success) return ;;
      failed) die "$DAG failed" ;;
    esac
    sleep "${POLL_SECONDS:-10}"
  done
  die "$DAG did not finish in ${DAG_TIMEOUT}s"
}
