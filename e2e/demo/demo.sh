#!/usr/bin/env bash
# The whole platform on this computer, to show it to people. For a presenter: docs/demo.md.
#
#   demo.sh start [full]   create the demo and run the pipeline once; `full` adds CDC and Grafana.
#                          Safe to repeat: it continues where the last start stopped
#   demo.sh source | run | gold | break-row | quarantine | quality | change-order
#                          one step to show; each prints what to look at
#   demo.sh ui             open the web pages on this computer, until Ctrl-C
#   demo.sh down           remove what `start` created
#
# The demo has a kind cluster and a kubeconfig of its own; the current kubectl context is neither
# read nor changed. kind-e2e.sh and kind-cdc-e2e.sh run these same commands in CI.
#
#   DEMO_CLUSTER       name of the kind cluster (default data-stack-demo)
#   DEMO_HOME          folder for the kubeconfig and the notes for `down` (default .demo/ in the repository)
#   DEMO_AIRFLOW_PORT  local port of Airflow (default 8080); DEMO_GRAFANA_PORT: of Grafana (3001)
#   DEMO_SKIP_CHECKS   1: do not check memory and disk
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_NAME=demo
DAG_TIMEOUT="${DAG_TIMEOUT:-3600}"
ALLOW_RETRIES="${ALLOW_RETRIES:-1}"
# shellcheck source=e2e/scripts/kind-lib.sh
source "$HERE/../scripts/kind-lib.sh"
# shellcheck source=e2e/scripts/pipeline-lib.sh
source "$HERE/../scripts/pipeline-lib.sh"

DEMO_HOME="${DEMO_HOME:-$ROOT/.demo}"
CLUSTER="${DEMO_CLUSTER:-data-stack-demo}"
[[ ! -f "$DEMO_HOME/cluster" ]] || CLUSTER="$(<"$DEMO_HOME/cluster")"
export KUBECONFIG="$DEMO_HOME/kubeconfig"
STARTING=0

title() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
look() { printf '\033[1mLook at:\033[0m %s\n' "$*"; }

finish_demo() {
  local status=$?
  trap - EXIT
  # shellcheck disable=SC2046 # one argument per background port-forward
  kill $(jobs -p) 2>/dev/null || true
  rm -rf "${WORKDIR:?}"
  if ((status != 0 && STARTING)); then
    log "the demo is not complete. What runs now:"
    kubectl get pods --all-namespaces >&2 || true
    log "run the same command again to continue, or 'make demo-down' to remove it"
  fi
  exit "$status"
}
trap finish_demo EXIT

# ------------------------------------------------------------------ what is needed first
require_tools() {
  local tool missing=""
  for tool in docker uv make curl python3 sha256sum; do
    command -v "$tool" >/dev/null || missing+=" $tool"
  done
  [[ -z "$missing" ]] || die "not installed:$missing (docs/demo.md, 'What you need')"
  python3 -I -c 'import tomllib, yaml' 2>/dev/null || die "python3 must be 3.11 or newer, with PyYAML"
  docker info >/dev/null 2>&1 || die "Docker does not answer: start it, and check that you may use it (docker info)"
}

free_memory_gib() {
  # On Docker Desktop the containers only get the memory of its virtual machine.
  local docker_kib available_kib
  docker_kib=$(($(docker info --format '{{.MemTotal}}') / 1024))
  available_kib="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)"
  echo $(((docker_kib < available_kib ? docker_kib : available_kib) / 1048576))
}

# require_room MEMORY_GIB DISK_GIB: docs/demo.md says where the numbers come from
require_room() {
  [[ "${DEMO_SKIP_CHECKS:-0}" != 1 ]] || return 0
  local memory disk folder instances
  memory="$(free_memory_gib)"
  folder="$(docker info --format '{{.DockerRootDir}}')"
  [[ -d "$folder" ]] || folder=/
  disk=$(($(df --output=avail --block-size=1M "$folder" | tail -n 1) / 1024))
  log "free: $memory GiB of memory (this needs $1), $disk GiB of disk (this needs $2)"
  ((memory >= $1)) || die "not enough free memory: close programs, or give Docker more. DEMO_SKIP_CHECKS=1 tries anyway"
  ((disk >= $2)) || die "not enough free disk in $folder. DEMO_SKIP_CHECKS=1 tries anyway"
  instances="$(cat /proc/sys/fs/inotify/max_user_instances 2>/dev/null || echo 512)"
  ((instances >= 512)) || log "if pods stop with 'too many open files': sudo sysctl fs.inotify.max_user_instances=512"
}

# ------------------------------------------------------------------ start
# Before an image is made: `down` removes only the ones that were not here before.
note_image() { docker image inspect "$1" >/dev/null 2>&1 || echo "$1" >>"$DEMO_HOME/images"; }

cluster_answers() { kubectl get --raw=/readyz >/dev/null 2>&1; }

ensure_cluster() {
  if [[ -f "$DEMO_HOME/ready" ]]; then
    cluster_answers || die "the cluster $CLUSTER does not answer. If Docker has just started, try again in a minute; else: make demo-down"
    return
  fi
  if cluster_exists "$CLUSTER"; then
    [[ -f "$DEMO_HOME/cluster" ]] \
      || die "there is a kind cluster $CLUSTER that this demo did not create. Choose another name with DEMO_CLUSTER"
    log "removing $CLUSTER: its creation was interrupted"
    kind delete cluster --name "$CLUSTER"
  fi
  mkdir -p "$DEMO_HOME"
  echo "$CLUSTER" >"$DEMO_HOME/cluster"
  note_image "$(awk '$1 == "image:" {print $2}' "$ROOT/k8s/kind/cluster.yaml")"
  create_cluster
  touch "$DEMO_HOME/ready"
}

# demo_image IMAGE COMPONENT FOLDER: build and load it, unless this demo has it already
demo_image() {
  if grep -qx "$1" "$DEMO_HOME/loaded" 2>/dev/null; then return; fi
  note_image "$1:dev"
  load_image "$@"
  echo "$1" >>"$DEMO_HOME/loaded"
}

is_installed() { [[ "$(release_status "$1" "$2")" == deployed ]]; }

# install_batch [HELM_ARGS_OF_AIRFLOW...]
install_batch() {
  local image component folder
  demo_image oltp-simulator oltp-simulator oltp_simulator
  checks images >"$WORKDIR/images"
  while read -r image component folder <&3; do
    demo_image "$image" "$component" "$folder"
  done 3<"$WORKDIR/images"
  if ! is_installed oltp sources; then install_sources; fi
  if ! is_installed airflow airflow; then install_airflow "$@"; fi
}

install_full() {
  if ! is_installed cdc-applier cdc; then
    note_image cdc-connect-strimzi:dev
    note_image cdc-applier:dev
    KIND_CLUSTER="$CLUSTER" "$ROOT/e2e/cdc/scripts/install-cdc.sh"
  fi
  if ! is_installed observability observability; then "$ROOT/e2e/cdc/scripts/install-observability.sh"; fi
}

has_succeeded() {
  [[ "$(airflow_sql "SELECT count(*) FROM dag_run WHERE dag_id = '$DAG' AND state = 'success'")" == [1-9]* ]]
}

start() {
  local size="${1:-light}" size_before="" airflow_args=()
  [[ "$size" == light || "$size" == full ]] || die "'start', or 'start full'"
  require_tools
  [[ ! -f "$DEMO_HOME/size" ]] || size_before="$(<"$DEMO_HOME/size")"
  case "$size_before:$size" in
    :light) require_room 7 40 ;;
    :full) require_room 11 50 ;;
    light:full) require_room 4 10 ;;
  esac
  STARTING=1
  "$ROOT/k8s/scripts/install-tools.sh" helm kind kubectl
  "$ROOT/k8s/scripts/deps.sh" 2>"$WORKDIR/deps.log" || { cat "$WORKDIR/deps.log" >&2; die "could not get the charts"; }

  ensure_cluster
  if [[ "$size" == full ]] && (($(docker info --format '{{.NCPU}}') < 6)); then
    # Next to Kafka a second pod would not get its CPU, and fail after two minutes of waiting.
    airflow_args=(--set-string runtime.extraEnv.AIRFLOW__CORE__MAX_ACTIVE_TASKS_PER_DAG=1)
  fi
  # Before the rest: what runs already must not count as memory that is missing in the next try.
  [[ -n "$size_before" ]] || echo light >"$DEMO_HOME/size"
  install_batch "${airflow_args[@]}"
  if [[ "$size" == full ]]; then
    install_full
    echo full >"$DEMO_HOME/size"
  fi
  if has_succeeded; then log "the pipeline has run already ('make demo-run' runs it again)"; else run; fi
  STARTING=0
  gold
  title "The demo runs"
  cat <<'TEXT'
What to say and in which order: docs/demo.md. The steps:
  make demo-ui            the web pages; keep it running in a second terminal
  make demo-source        an order in the source databases
  make demo-gold          the results
  make demo-break-row     an order that a quality rule will reject
  make demo-run           the nightly pipeline, again
  make demo-quarantine    the rejected order, and why
  make demo-quality       what the quality rules found
TEXT
  if [[ "$(<"$DEMO_HOME/size")" == full ]]; then
    echo "  make demo-change-order  a change that arrives in the lake by itself (CDC)"
  fi
  echo "  make demo-down          remove everything"
}

# ------------------------------------------------------------------ steps
require_demo() {
  [[ -f "$KUBECONFIG" ]] || die "there is no demo here: make demo"
  cluster_answers || die "the cluster of the demo does not answer (is Docker running?)"
}

# commerce_sql FILE [PSQL_ARGS...]
commerce_sql() {
  local file="$HERE/sql/$1"
  shift
  kubectl -n sources exec -i commerce-postgres-0 -- psql -X -q -v ON_ERROR_STOP=1 -U postgres -d commerce "$@" <"$file"
}

source_databases() {
  title "The source: PostgreSQL (the shop)"
  commerce_sql source_commerce.sql
  title "The source: MySQL (the warehouses)"
  # Over TCP, like the jobs and the probes: CI found no socket file in the pod.
  # shellcheck disable=SC2016 # the password is a variable of the container
  kubectl -n sources exec -i operations-mysql-0 -- \
    sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -h 127.0.0.1 -uroot --default-character-set=utf8mb4 --table operations' <"$HERE/sql/source_operations.sql"
  look "two databases that know nothing of each other; they share the order number."
}

run() {
  title "The nightly pipeline: databases -> bronze -> silver -> gold"
  start_run
  wait_for_run "$RUN_ID"
  log "run $RUN_ID succeeded"
}

break_row() {
  title "A row that a quality rule rejects"
  commerce_sql break_row.sql
  look "grand_total. PostgreSQL accepts it: subtotal + shipping + tax - discount is still the total."
  echo "The lake knows nothing yet: make demo-run, then make demo-quarantine."
}

show() {
  use_lake
  checks "show-$1"
}

gold() {
  title "Gold: the numbers people use"
  show gold
  look "the refunds. They count on the day of the refund, so a day can be negative (docs/business-rules.md)."
}

quarantine() {
  title "Quarantine: the rows that the last run rejected"
  show quarantine
  look "_rejection_reason, the rule. A row that is here is not in silver, and so not in gold."
}

quality() {
  title "Quality results: what every rule found, run by run"
  show quality
  look "violations. A rule with action warn only counts, quarantine takes the row out, fail stops the job."
}

change_order() {
  local note order_id
  is_installed cdc-applier cdc || die "this step needs CDC: make demo-full"
  title "A change that arrives by itself (CDC)"
  note="Demo: ring twice, please ($(date +%H:%M:%S))"
  kubectl -n cdc get configmap cdc-applier-jobs -o yaml >"$WORKDIR/applier-jobs.yaml"
  use_lake
  order_id="$(commerce_sql change_order.sql -At -v note="$note")"
  [[ -n "$order_id" ]] || die "there is no order to change"
  echo "PostgreSQL: order $order_id has a new note, '$note'"
  uv run --quiet --frozen --project "$ROOT/e2e/cdc" cdc-follow "$WORKDIR/applier-jobs.yaml" \
    --table sales.orders --key "order_id=$order_id" --column notes --value "$note" || die "the change did not arrive"
  look "the seconds. Nobody started a job: Debezium read the change in the log of the database."
}

# keep_forwarding NAMESPACE SERVICE LOCAL_PORT PORT: start again when the pod restarts.
# INT too: Ctrl-C reaches this subshell before the script can stop it.
keep_forwarding() {
  local child=""
  trap 'kill "$child" 2>/dev/null; exit' TERM INT
  while true; do
    kubectl -n "$1" port-forward "service/$2" "$3:$4" >/dev/null 2>&1 &
    child=$!
    wait "$child" || true
    sleep 2
  done
}
# open_page NAME PORT_VARIABLE NAMESPACE SERVICE LOCAL_PORT PORT
open_page() {
  if port_is_open "$5" 2>/dev/null; then die "port $5 is in use by another program: choose one with $2"; fi
  keep_forwarding "$3" "$4" "$5" "$6" &
  TRY_EVERY=0.2 wait_until 60 "$1" port_is_open "$5"
}
ui() {
  local airflow_port="${DEMO_AIRFLOW_PORT:-8080}" grafana_port="${DEMO_GRAFANA_PORT:-3001}"
  title "Web pages"
  open_page Airflow DEMO_AIRFLOW_PORT airflow airflow-webserver "$airflow_port" 8080
  echo "Airflow  http://localhost:$airflow_port/dags/$DAG/grid  user admin, password admin"
  if is_installed observability observability; then
    open_page Grafana DEMO_GRAFANA_PORT observability grafana "$grafana_port" 80
    echo "Grafana  http://localhost:$grafana_port/dashboards  user admin, password $(secret observability grafana admin-password)"
    look "the dashboards Pipelines and CDC, in the folder Data stack."
  fi
  echo "Ctrl-C closes them."
  wait
}

# ------------------------------------------------------------------ down
down() {
  local image
  if [[ ! -f "$DEMO_HOME/cluster" ]]; then log "there is no demo to remove"; return; fi
  command -v kind >/dev/null || "$ROOT/k8s/scripts/install-tools.sh" kind
  log "removing the cluster $CLUSTER"
  kind delete cluster --name "$CLUSTER"
  if [[ -f "$DEMO_HOME/images" ]]; then
    while read -r image <&3; do
      docker image inspect "$image" >/dev/null 2>&1 || continue
      docker image rm "$image" >/dev/null || log "could not remove the image $image"
    done 3< <(sort -u "$DEMO_HOME/images")
  fi
  rm -f "${DEMO_HOME:?}"/{cluster,ready,size,images,loaded,kubeconfig,kubeconfig.lock}
  rmdir "$DEMO_HOME" 2>/dev/null || log "kept $DEMO_HOME: it holds other files"
  log "removed. Kept, because other work uses them: the Docker build cache and the tools in k8s/.bin"
}

command="${1:-}"
case "$command" in
  start) shift; start "$@" ;;
  source) require_demo; source_databases ;;
  run | gold | quarantine | quality | ui) require_demo; "$command" ;;
  break-row) require_demo; break_row ;;
  change-order) require_demo; change_order ;;
  down) down ;;
  *) sed -n '2,/^set -/{/^#/s/^# \{0,1\}//p}' "${BASH_SOURCE[0]}" >&2; exit 2 ;;
esac
