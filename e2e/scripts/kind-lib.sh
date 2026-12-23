#!/usr/bin/env bash
# Functions for a platform on kind: the tests (kind-e2e.sh, cdc/scripts/) and the demo (demo/demo.sh).
# Source it, do not run it. A test sets LOG_NAME, defines `diagnose` (printed when it fails) and
# calls start_cluster first; the demo keeps its cluster and calls create_cluster itself.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CHARTS="$ROOT/k8s/charts"
export PATH="$ROOT/k8s/.bin:$PATH"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT  # until start_cluster replaces it
CLUSTER_READY=0

log() { printf '\033[1m[%s %4ss]\033[0m %s\n' "$LOG_NAME" "$SECONDS" "$*" >&2; }
section() { printf '\n----- %s\n' "$*" >&2; }
die() { log "FAILED: $*"; exit 1; }

diagnose_cluster() {
  section "disk"; df -h / >&2
  ((CLUSTER_READY)) || return 0
  section "pods"; kubectl get pods -A -o wide >&2
  section "node resources"; kubectl describe nodes | sed -n '/^Allocated resources/,/^Events/p' >&2
  section "warnings"; kubectl get events -A --field-selector type=Warning --sort-by=.lastTimestamp | tail -n 60 >&2
}
finish() {
  local status=$?
  trap - EXIT
  set +e
  if ((status != 0)); then
    # A cluster that somebody else creates (the demo) may answer before the script knows.
    if ! ((CLUSTER_READY)) && kubectl get --raw=/readyz >/dev/null 2>&1; then CLUSTER_READY=1; fi
    diagnose_cluster
    ((CLUSTER_READY)) && diagnose
  fi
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

# use_cluster NAME KUBECONFIG: a test cluster, deleted when the script ends unless KEEP_CLUSTER=1
use_cluster() {
  CLUSTER="$1"
  export KUBECONFIG="$2"
  trap finish EXIT
}
# start_cluster NAME: create it
start_cluster() {
  use_cluster "$1" "$WORKDIR/kubeconfig"
  create_cluster
  CLUSTER_READY=1
}

cluster_exists() { grep -qx "$1" <<<"$(kind get clusters 2>/dev/null)"; }
# The kind cluster $CLUSTER with this repository mounted, or the copy of it in $CLUSTER_FILES. Its access goes to
# $KUBECONFIG, a file of the caller, so the kubectl context of the user never changes.
create_cluster() {
  sed "s#REPO_ROOT#${CLUSTER_FILES:-$ROOT}#" "$ROOT/k8s/kind/cluster.yaml" >"$WORKDIR/kind.yaml"
  log "creating kind cluster $CLUSTER"
  kind create cluster --name "$CLUSTER" --config "$WORKDIR/kind.yaml" --wait 120s
}

# load_image IMAGE COMPONENT FOLDER [MAKE_TARGET]: build IMAGE:dev and load it into $CLUSTER
load_image() {
  local image="$1:dev" target="${4:-image}" build_args="${DOCKER_BUILD_ARGS:-}"
  # The cache the component's own CI job writes; it is only read here.
  if [[ -n "${ACTIONS_RUNTIME_TOKEN:-}" ]]; then build_args="--load --cache-from type=gha,scope=$2"; fi
  # Always built, never reused by name: an old image would test code that is not in the tree.
  log "building $image"
  make --no-print-directory -C "$ROOT/$3" "$target" IMAGE_TAG=dev DOCKER_BUILD_ARGS="$build_args" \
    >"$WORKDIR/build.log" 2>&1 || { tail -n 80 "$WORKDIR/build.log" >&2; die "could not build $image"; }
  log "loading $image"
  kind load docker-image "$image" --name "$CLUSTER" >/dev/null
  # A CI runner cannot hold every image twice; on a laptop the images and the build cache stay.
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    docker image rm "$image" >/dev/null
    docker buildx prune --all --force >/dev/null
  fi
}
log_free_disk() { log "disk after loading the images: $(df -h --output=avail / | tail -n 1 | tr -d ' ') free"; }

# release_status NAME NAMESPACE: deployed, failed, pending-install, ...; nothing when it does not exist
release_status() {
  helm list --all --namespace "$2" --filter "^$1\$" --output json | sed -n 's/.*"status":"\([^"]*\)".*/\1/p'
}
# release NAME NAMESPACE CHART [HELM_ARGS...]: install a chart with its values-local.yaml.
# Also finishes an install that failed, or that was killed: Helm refuses to touch a pending release.
release() {
  local name="$1" namespace="$2" chart="$CHARTS/$3"
  shift 3
  if [[ "$(release_status "$name" "$namespace")" == pending-* ]]; then
    log "removing $name: its last install was interrupted"
    helm uninstall "$name" -n "$namespace" --wait >/dev/null
  fi
  helm upgrade --install "$name" "$chart" -n "$namespace" -f "$chart/values-local.yaml" "$@" >/dev/null
}

# The namespaces, the lake and the seeded source databases. Needs the oltp-simulator image.
install_sources() {
  log "installing pipeline-runtime, minio and oltp-simulator"
  release runtime default pipeline-runtime --wait
  release minio lake minio --wait --timeout 5m
  # No --wait: the seed hook is the readiness gate. No workload: the tables must not change
  # while they are compared with the lake.
  release oltp sources oltp-simulator \
    --set workload.enabled=false --set-string seed.env.OLTP_SEED_SCALE=0.1 --timeout 10m
}

# succeeds_within SECONDS COMMAND...: whether COMMAND does, tried every $TRY_EVERY seconds
succeeds_within() {
  local deadline=$((SECONDS + $1))
  shift
  until "$@" >/dev/null 2>&1; do
    ((SECONDS < deadline)) || return 1
    sleep "${TRY_EVERY:-3}"
  done
}
# wait_until SECONDS DESCRIPTION COMMAND...: until COMMAND succeeds
wait_until() {
  local seconds="$1" description="$2"
  shift 2
  succeeds_within "$seconds" "$@" || die "timed out waiting for $description"
}
port_is_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1"); }
# wait_for_service NAMESPACE SERVICE: until a pod answers for it. `kubectl port-forward` ends at once when the pod
# is not running yet, and `helm --wait` does not wait for pods that an operator makes, such as Prometheus.
service_has_pod() {
  [[ -n "$(kubectl -n "$1" get endpointslices -l "kubernetes.io/service-name=$2" \
    -o jsonpath='{.items[*].endpoints[?(@.conditions.ready==true)].addresses[0]}')" ]]
}
wait_for_service() { TRY_EVERY=1 wait_until 180 "a ready pod of $1/$2" service_has_pod "$1" "$2"; }
# open_forward OUTPUT NAMESPACE SERVICE PORTS CHECK...: a port-forward in the background, open when CHECK succeeds.
# In CI one has hung without a word, with its pod ready and the cluster idle; why is not known. So a try that does
# not open is replaced, and what kubectl did (-v=6: its requests, no secrets) goes to the log.
open_forward() {
  local output="$1" namespace="$2" service="$3" ports="$4" try pid
  shift 4
  wait_for_service "$namespace" "$service"
  for try in 1 2 3; do
    kubectl -v=6 -n "$namespace" port-forward "service/$service" "$ports" >"$output" 2>&1 &
    pid=$!
    if TRY_EVERY=0.2 succeeds_within "${FORWARD_TIMEOUT:-15}" "$@"; then return; fi
    log "port-forward to $service did not open (try $try of 3), kubectl said:"
    tail -n 30 "$output" >&2
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  done
  die "no port-forward to $service"
}
# forward NAMESPACE SERVICE LOCAL_PORT PORT
forward() {
  # Otherwise the caller would talk to whatever program has the port, such as another database.
  if port_is_open "$3" 2>/dev/null; then die "port $3 is in use by another program"; fi
  open_forward "$WORKDIR/forward-$2" "$1" "$2" "$3:$4" port_is_open "$3"
}
# forward_to_free_port NAMESPACE SERVICE PORT: kubectl picks a free local port, put in $LOCAL_PORT
forward_to_free_port() {
  local output="$WORKDIR/forward-$2"
  open_forward "$output" "$1" "$2" ":$3" grep -q 'Forwarding from 127' "$output"
  # shellcheck disable=SC2034 # read by the caller
  LOCAL_PORT="$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9]*\) .*/\1/p' "$output")"
}
# secret NAMESPACE NAME KEY
secret() { kubectl -n "$1" get secret "$2" -o "jsonpath={.data.$3}" | base64 -d; }
