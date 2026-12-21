#!/usr/bin/env bash
# make test-integration: create a kind cluster, install pipeline-runtime + minio +
# oltp-simulator (databases + bootstrap; seed/workload only when the oltp-simulator:dev
# image exists locally), check the contract objects, RBAC and the CDC settings of the
# databases, then delete the cluster (KEEP_CLUSTER=1 keeps it).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HERE/.bin:$PATH"
CLUSTER="${KIND_CLUSTER:-data-stack-smoke}"
KUBECONFIG="$(mktemp)"
export KUBECONFIG
log() { printf '\033[1m[kind-smoke]\033[0m %s\n' "$*" >&2; }
cleanup() {
  if [[ "${KEEP_CLUSTER:-0}" == 1 ]]; then log "cluster kept: KUBECONFIG=$KUBECONFIG"; return; fi
  kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
}
trap cleanup EXIT

cfg="$(mktemp)"
sed "s#REPO_ROOT#$(cd "$HERE/.." && pwd)#" "$HERE/kind/cluster.yaml" > "$cfg"
log "creating kind cluster $CLUSTER"
kind create cluster --name "$CLUSTER" --config "$cfg" --wait 120s
for img in postgres:16 mysql:8.0 pgsty/minio:RELEASE.2026-08-04T00-00-00Z pgsty/mc:RELEASE.2026-12-16T00-00-00Z; do
  docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img" >/dev/null
  kind load docker-image "$img" --name "$CLUSTER" >/dev/null
done
sim_flags=(--set seed.enabled=false --set workload.enabled=false)
if docker image inspect oltp-simulator:dev >/dev/null 2>&1; then
  kind load docker-image oltp-simulator:dev --name "$CLUSTER" >/dev/null
  sim_flags=()
  log "oltp-simulator:dev found: seed + workload enabled"
fi

C="$HERE/charts"
helm install runtime "$C/pipeline-runtime" -f "$C/pipeline-runtime/values-local.yaml" --wait
helm install minio "$C/minio" -n lake -f "$C/minio/values-local.yaml" --wait --timeout 5m
# no --wait: the post-install hooks (bootstrap, seed) are the readiness gate (README)
helm install oltp "$C/oltp-simulator" -n sources -f "$C/oltp-simulator/values-local.yaml" "${sim_flags[@]}" --timeout 10m

log "checks"
kubectl -n data-pipelines get configmap lake-config db-commerce db-operations >/dev/null
kubectl -n data-pipelines get secret lake-s3-credentials db-commerce-bronze-reader >/dev/null
kubectl -n cdc get secret db-commerce-debezium db-operations-debezium >/dev/null
kubectl auth can-i create pods -n data-pipelines --as system:serviceaccount:airflow:airflow-worker | grep -qx yes
kubectl auth can-i get pods/log -n data-pipelines --as system:serviceaccount:airflow:airflow-triggerer | grep -qx yes
if kubectl auth can-i create pods -n sources --as system:serviceaccount:airflow:airflow-worker >/dev/null; then
  echo "airflow-worker must not create pods outside data-pipelines"; exit 1
fi
pg() { kubectl -n sources exec commerce-postgres-0 -- env PGPASSWORD=admin-dev-only psql -h 127.0.0.1 -U postgres -d commerce -tAc "$1"; }
my() { kubectl -n sources exec operations-mysql-0 -- sh -c "mysql -h 127.0.0.1 -uroot -padmin-dev-only -N -e \"$1\" 2>/dev/null"; }
[[ "$(pg 'SHOW wal_level')" == logical ]] || { echo "wal_level is not logical"; exit 1; }
[[ "$(pg "SELECT rolreplication FROM pg_roles WHERE rolname='debezium'")" == t ]] || { echo "debezium has no REPLICATION"; exit 1; }
[[ "$(my 'SELECT @@binlog_format, @@binlog_row_image, @@gtid_mode' | tr '\t' ' ')" == "ROW FULL ON" ]] || { echo "mysql binlog settings wrong"; exit 1; }
# Output is captured before matching: `grep -q` closes the pipe at the first match, and with
# pipefail a producer that is still printing (kubectl run --rm) then fails with SIGPIPE (141).
[[ "$(my "SHOW GRANTS FOR 'debezium'@'%'")" == *'REPLICATION SLAVE'* ]] || { echo "debezium grants missing"; exit 1; }
# a pod in data-pipelines reaches the database through the contract DNS name, as bronze_reader
probe="$(kubectl -n data-pipelines run pg-probe --rm -i --restart=Never --image=postgres:16 --image-pull-policy=Never \
  --overrides='{"apiVersion":"v1","spec":{"securityContext":{"runAsUser":999,"runAsNonRoot":true}}}' \
  --env PGPASSWORD=bronze-dev-only -- \
  psql -h commerce-postgres.sources.svc.cluster.local -U bronze_reader -d commerce -tAc 'select 1')"
grep -qx 1 <<< "$probe" || { echo "pg-probe did not reach the database: $probe"; exit 1; }
log "SMOKE OK"
