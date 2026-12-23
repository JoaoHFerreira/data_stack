#!/usr/bin/env bash
# The integration tests of lineage. test_trino.py asks Trino itself, in a container of the image that the chart
# runs, started here and removed at the end; LINEAGE_TRINO_URL names a Trino that runs already instead.
# It takes the longest, so it runs beside the other tests, and its own tests run at the same time.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
UV=(uv run --quiet --frozen --all-groups)
PYTEST=("${UV[@]}" pytest -q -p no:cacheprovider)
TRINO_TESTS=tests/integration/test_trino.py
container="lineage-test-trino-$$"
# The image as it is takes 80% of its limit as heap: with less than this, parallel queries get it killed.
memory=3g

run_trino_tests() {
  if [[ -z "${LINEAGE_TRINO_URL:-}" ]]; then
    image="$("${UV[@]}" python -c 'import yaml
image = yaml.safe_load(open("../k8s/charts/trino/values.yaml"))["image"]
print(image["repository"] + ":" + image["tag"])')"
    docker run --detach --name "$container" --memory "$memory" --publish 127.0.0.1::8080 "$image" >/dev/null
    address="$(docker port "$container" 8080/tcp)"
    export LINEAGE_TRINO_URL="http://$address"
  fi
  if ! "${PYTEST[@]}" -n 4 "$TRINO_TESTS"; then
    docker logs --tail 40 "$container" 2>&1 || true
    return 1
  fi
}

log="$(mktemp)"
trino=""
cleanup() {
  [[ -z "$trino" ]] || kill "$trino" 2>/dev/null || true
  docker rm --force --volumes "$container" >/dev/null 2>&1 || true
  rm -f "$log"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

"${UV[@]}" true  # one sync of the environment, before two runs use it
run_trino_tests >"$log" 2>&1 &
trino=$!
failed=0
"${PYTEST[@]}" tests/integration --ignore="$TRINO_TESTS" || failed=1
wait "$trino" || failed=1
trino=""
echo "--- $TRINO_TESTS"
cat "$log"
exit "$failed"
