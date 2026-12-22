#!/usr/bin/env bash
# Functions of the tests that run on kind (kind-e2e.sh, cdc/scripts/). Source it, do not run it.
# A test sets LOG_NAME, defines `diagnose` (printed when it fails) and calls start_cluster first.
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

# start_cluster NAME: new kind cluster, deleted when the script ends unless KEEP_CLUSTER=1
start_cluster() {
  CLUSTER="$1"
  export KUBECONFIG="$WORKDIR/kubeconfig"
  trap finish EXIT
  sed "s#REPO_ROOT#$ROOT#" "$ROOT/k8s/kind/cluster.yaml" >"$WORKDIR/kind.yaml"
  log "creating kind cluster $CLUSTER"
  kind create cluster --name "$CLUSTER" --config "$WORKDIR/kind.yaml" --wait 120s
  CLUSTER_READY=1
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

# The namespaces, the lake and the seeded source databases. Needs the oltp-simulator image.
install_sources() {
  log "installing pipeline-runtime, minio and oltp-simulator"
  helm install runtime "$CHARTS/pipeline-runtime" -f "$CHARTS/pipeline-runtime/values-local.yaml" --wait >/dev/null
  helm install minio "$CHARTS/minio" -n lake -f "$CHARTS/minio/values-local.yaml" --wait --timeout 5m >/dev/null
  # No --wait: the seed hook is the readiness gate. No workload: the tables must not change
  # while they are compared with the lake.
  helm install oltp "$CHARTS/oltp-simulator" -n sources -f "$CHARTS/oltp-simulator/values-local.yaml" \
    --set workload.enabled=false --set-string seed.env.OLTP_SEED_SCALE=0.1 --timeout 10m >/dev/null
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
port_is_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1"); }
# forward NAMESPACE SERVICE LOCAL_PORT PORT
forward() {
  kubectl -n "$1" port-forward "service/$2" "$3:$4" >/dev/null &
  wait_until 30 "port-forward to $2" port_is_open "$3"
}
# secret NAMESPACE NAME KEY
secret() { kubectl -n "$1" get secret "$2" -o "jsonpath={.data.$3}" | base64 -d; }
