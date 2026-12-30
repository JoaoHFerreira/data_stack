#!/usr/bin/env bash
# Signs in at a real provider: Keycloak, on a kind cluster that is gone afterwards. Keycloak is not a part of
# the platform; it plays the company that people sign in with. Its people are invented, and its passwords are
# made here and never printed.
set -euo pipefail
LOG_NAME=keycloak
# shellcheck source=../../e2e/scripts/kind-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../e2e/scripts/kind-lib.sh"
# 26.8.2, from Docker Hub, where the project publishes it too.
FROM=keycloak/keycloak@sha256:8671e6d0c04be1cbad611282a4f01180c548af08a2b028686b00245e90c24406
IMAGE=portal-test-keycloak:26.8.2
PORT="${KEYCLOAK_PORT:-18180}"

diagnose() {
  section "keycloak"
  kubectl logs deployment/keycloak --tail=60 >&2
}

"$ROOT/k8s/scripts/install-tools.sh" kind kubectl >"$WORKDIR/tools.log" 2>&1 ||
  { cat "$WORKDIR/tools.log" >&2; die "could not install kind and kubectl"; }
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
  die "port $PORT is in use: choose another with KEYCLOAK_PORT"
fi
docker pull --quiet "$FROM" >/dev/null
docker tag "$FROM" "$IMAGE"
start_cluster "portal-test-keycloak"
kind load docker-image "$IMAGE" --name "$CLUSTER" >/dev/null

KEYCLOAK_CLIENT_SECRET="$(openssl rand -hex 24)"
KEYCLOAK_PASSWORD="$(openssl rand -hex 24)"
export KEYCLOAK_CLIENT_SECRET KEYCLOAK_PASSWORD
export KEYCLOAK_ISSUER="http://localhost:$PORT/realms/shop"
python3 -c 'import os, string, sys; print(string.Template(sys.stdin.read()).substitute(os.environ))' \
  <"$ROOT/portal/integration/keycloak-people.json" >"$WORKDIR/shop.json"
kubectl create secret generic people --from-file="$WORKDIR/shop.json" >/dev/null
kubectl apply -f "$ROOT/portal/integration/keycloak.yaml" >/dev/null
log "waiting for Keycloak"
kubectl rollout status deployment/keycloak --timeout=240s >/dev/null || die "Keycloak did not start"
kubectl port-forward deployment/keycloak "$PORT:8080" >"$WORKDIR/forward.log" 2>&1 &
curl --silent --show-error --fail --noproxy localhost --retry 30 --retry-delay 1 --retry-connrefused \
  --output /dev/null "$KEYCLOAK_ISSUER/.well-known/openid-configuration" || die "Keycloak does not answer"

log "signing in"
uv run --quiet --frozen --directory "$ROOT/portal/server" pytest -q -p no:cacheprovider integration/keycloak_sign_in.py
log "done"
