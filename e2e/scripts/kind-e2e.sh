#!/usr/bin/env bash
# make test-integration: run the pipeline commerce__lake_daily for real and check its data.
# On a new kind cluster it builds and loads the images of the pipeline, installs
# pipeline-runtime, minio, oltp-simulator (seeded, no workload) and airflow, unpauses the DAG,
# waits for the run Airflow schedules, and compares bronze, silver and gold with the source tables.
# On failure it prints task states, events and logs. KEEP_CLUSTER=1 keeps the cluster.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
CHARTS="$ROOT/k8s/charts"
export PATH="$ROOT/k8s/.bin:$PATH"
CLUSTER="${KIND_CLUSTER:-data-stack-e2e}"
DAG=commerce__lake_daily
DAG_TIMEOUT="${DAG_TIMEOUT:-2400}"
WORKDIR="$(mktemp -d)"
export KUBECONFIG="$WORKDIR/kubeconfig"
CLUSTER_READY=0
log() { printf '\033[1m[kind-e2e %4ss]\033[0m %s\n' "$SECONDS" "$*" >&2; }
section() { printf '\n----- %s\n' "$*" >&2; }
die() { log "FAILED: $*"; exit 1; }

checks() { uv run --quiet --frozen --project "$HERE" pipeline-e2e "$@"; }
airflow_sql() { kubectl -n airflow exec airflow-metadata-db-0 -- psql -U airflow -d airflow -tAc "$1"; }
# Read with SQL: each Airflow CLI call is a second interpreter in the scheduler's memory limit.
task_states() {
  airflow_sql "SELECT string_agg(task_id || '=' || coalesce(state, 'waiting'), ' ' ORDER BY task_id)
               FROM task_instance WHERE dag_id = '$DAG'"
}

diagnose() {
  section "disk"; df -h / >&2
  ((CLUSTER_READY)) || return 0
  section "pods"; kubectl get pods -A -o wide >&2
  section "node resources"; kubectl describe nodes | sed -n '/^Allocated resources/,/^Events/p' >&2
  section "warnings"; kubectl get events -A --field-selector type=Warning --sort-by=.lastTimestamp | tail -n 60 >&2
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
}
finish() {
  local status=$?
  trap - EXIT
  set +e
  ((status == 0)) || diagnose
  # shellcheck disable=SC2046 # one argument per background port-forward
  kill $(jobs -p) 2>/dev/null
  if [[ "${KEEP_CLUSTER:-0}" == 1 ]]; then
    log "cluster kept: KUBECONFIG=$KUBECONFIG"
  else
    kind delete cluster --name "$CLUSTER" >/dev/null 2>&1
    rm -rf "$WORKDIR"
  fi
  exit "$status"
}
trap finish EXIT

# load_image IMAGE COMPONENT FOLDER
load_image() {
  local image="$1:dev" build_args="${DOCKER_BUILD_ARGS:-}"
  # The cache the component's own CI job writes; it is only read here.
  if [[ -n "${ACTIONS_RUNTIME_TOKEN:-}" ]]; then build_args="--load --cache-from type=gha,scope=$2"; fi
  # Always built, never reused by name: an old image would test code that is not in the tree.
  log "building $image"
  make --no-print-directory -C "$ROOT/$3" image IMAGE_TAG=dev DOCKER_BUILD_ARGS="$build_args" \
    >"$WORKDIR/build.log" 2>&1 || { tail -n 80 "$WORKDIR/build.log" >&2; die "could not build $image"; }
  log "loading $image"
  kind load docker-image "$image" --name "$CLUSTER" >/dev/null
  # A CI runner cannot hold every image twice; on a laptop the images and the build cache stay.
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    docker image rm "$image" >/dev/null
    docker buildx prune --all --force >/dev/null
  fi
}

# wait_until SECONDS DESCRIPTION COMMAND...: until COMMAND succeeds
wait_until() {
  local deadline=$((SECONDS + $1)) description="$2"
  shift 2
  until "$@" >/dev/null 2>&1; do
    ((SECONDS < deadline)) || die "timed out waiting for $description"
    sleep 3
  done
}
dag_is_registered() { [[ "$(airflow_sql "SELECT is_active FROM dag WHERE dag_id = '$DAG'")" == t ]]; }
port_is_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1"); }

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

# forward NAMESPACE SERVICE LOCAL_PORT PORT
forward() {
  kubectl -n "$1" port-forward "service/$2" "$3:$4" >/dev/null &
  wait_until 30 "port-forward to $2" port_is_open "$3"
}
secret() { kubectl -n data-pipelines get secret "$1" -o "jsonpath={.data.$2}" | base64 -d; }

checks images >"$WORKDIR/images"
sed "s#REPO_ROOT#$ROOT#" "$ROOT/k8s/kind/cluster.yaml" >"$WORKDIR/kind.yaml"
log "creating kind cluster $CLUSTER"
kind create cluster --name "$CLUSTER" --config "$WORKDIR/kind.yaml" --wait 120s
CLUSTER_READY=1
load_image oltp-simulator oltp-simulator oltp_simulator
while read -r image component folder <&3; do
  load_image "$image" "$component" "$folder"
done 3<"$WORKDIR/images"
log "disk after loading the images: $(df -h --output=avail / | tail -n 1 | tr -d ' ') free"

log "installing pipeline-runtime, minio and oltp-simulator"
helm install runtime "$CHARTS/pipeline-runtime" -f "$CHARTS/pipeline-runtime/values-local.yaml" --wait >/dev/null
helm install minio "$CHARTS/minio" -n lake -f "$CHARTS/minio/values-local.yaml" --wait --timeout 5m >/dev/null
# No --wait: the seed hook is the readiness gate. No workload: the tables must not change
# between the bronze jobs and the comparison.
helm install oltp "$CHARTS/oltp-simulator" -n sources -f "$CHARTS/oltp-simulator/values-local.yaml" \
  --set workload.enabled=false --set-string seed.env.OLTP_SEED_SCALE=0.1 --timeout 10m >/dev/null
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
COMMERCE_PORT=15432 COMMERCE_PASSWORD="$(secret db-commerce-bronze-reader password)" \
  OPERATIONS_PORT=13306 OPERATIONS_PASSWORD="$(secret db-operations-bronze-reader password)" \
  AWS_ENDPOINT_URL_S3=http://127.0.0.1:19000 LAKE_BUCKET=lake \
  AWS_ACCESS_KEY_ID="$(secret lake-s3-credentials AWS_ACCESS_KEY_ID)" \
  AWS_SECRET_ACCESS_KEY="$(secret lake-s3-credentials AWS_SECRET_ACCESS_KEY)" \
  checks check-lake || die "the lake does not match the sources"
log "E2E OK"
