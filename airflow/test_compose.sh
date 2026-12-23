#!/usr/bin/env bash
# `make test-compose`: docker-compose.yml on an empty database. It runs from a copy of this folder
# with an empty home directory, so it sees whatever the stack writes to either, and damages neither.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
mkdir -p "$tmp/repo/airflow" "$tmp/home"
cp -R "$here/docker-compose.yml" "$here/compose.test.yml" "$here/dags" "$tmp/repo/airflow/"

# The docker client keeps its settings and plugins in the real home directory
export DOCKER_CONFIG="${DOCKER_CONFIG:-$HOME/.docker}"
export HOME="$tmp/home"
unset AIRFLOW_KUBECONFIG AIRFLOW_UID COMPOSE_FILE

compose() {
  docker compose -p "${COMPOSE_TEST_PROJECT:-airflow-compose-test}" \
    -f "$tmp/repo/airflow/docker-compose.yml" -f "$tmp/repo/airflow/compose.test.yml" "$@"
}
cleanup() {
  compose down --volumes >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

fail() { echo "test-compose: $*" >&2; exit 1; }
# Names, owners, modes, sizes and times of everything in the copy and the home directory
snapshot() { (cd "$tmp" && ls -lnAR repo home); }

# Web page and scheduler healthy, with the login and the DAGs (the scheduler needs a moment to read them)
before=$(snapshot)
if ! compose up --detach --quiet-pull --wait --wait-timeout 180 airflow-webserver airflow-scheduler; then
  compose logs --tail 30 airflow-init airflow-scheduler
  fail "the stack did not start"
fi
compose exec -T airflow-webserver bash -c '
  for _ in {1..30}; do
    curl --fail --silent --user airflow:airflow "http://localhost:8080/api/v1/dags" | grep -q commerce__lake_daily && exit
    sleep 2
  done
  echo "the API does not list commerce__lake_daily"; exit 1'
compose exec -T airflow-scheduler airflow dags list

diff <(echo "$before") <(snapshot) || fail "the stack changed the checkout or the home directory (above)"
compose exec -T airflow-scheduler test ! -s /home/airflow/.kube/config ||
  fail "without AIRFLOW_KUBECONFIG the containers must have an empty kubeconfig"

# Switched on as README.md says, Airflow connects to the cluster of the file. The user of the
# containers is set to the owner of the file, which is private, as kubectl and kind write it.
mkdir "$HOME/.kube"
cat >"$HOME/.kube/config" <<'KUBECONFIG'
apiVersion: v1
kind: Config
current-context: test
clusters: [{name: test, cluster: {server: "https://cluster.invalid:6443"}}]
users: [{name: test, user: {token: not-a-real-token}}]
contexts: [{name: test, context: {cluster: test, user: test}}]
KUBECONFIG
chmod 600 "$HOME/.kube/config"
echo 'AIRFLOW_KUBECONFIG=~/.kube/config' >"$tmp/repo/airflow/.env"
server=$(AIRFLOW_UID=$(id -u) compose run --rm --no-deps -T airflow-scheduler python -c '
from airflow.providers.cncf.kubernetes.hooks.kubernetes import KubernetesHook
print("server=" + KubernetesHook().get_conn().configuration.host)' 2>&1) || fail "cannot use the kubeconfig: $server"
grep -qx 'server=https://cluster.invalid:6443' <<<"$server" || fail "not the cluster of the kubeconfig: $server"
rm "$tmp/repo/airflow/.env"

if AIRFLOW_KUBECONFIG="$HOME/no-such-file" compose run --rm --no-deps -T airflow-scheduler true >/dev/null 2>&1; then
  fail "a kubeconfig that does not exist was accepted"
fi
[ ! -e "$HOME/no-such-file" ] || fail "docker created the missing kubeconfig"

# Another user than the image's, as a Linux user with a kubeconfig sets it
AIRFLOW_UID=12345 compose run --rm --no-deps -T airflow-init >/dev/null 2>&1 ||
  fail "airflow-init failed with another AIRFLOW_UID"

if compose run --rm --no-deps -T -e AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=postgresql+psycopg2://airflow:airflow@no-such-host/airflow \
  airflow-init >/dev/null 2>&1; then
  fail "airflow-init succeeded without a database"
fi
echo "test-compose: passed"
