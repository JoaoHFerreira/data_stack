#!/usr/bin/env bash
# End-to-end: run the IMAGE (default rust-silver:dev) with --network host on bronze Parquet files that
# tests/e2e_data.py writes, then check what it wrote: the job file examples/orders.yaml on a mounted
# local lake, a job on S3 (TEST_S3_ENDPOINT, or a moto started here on TEST_MOTO_PORT, default 9105)
# and a job that its quality gate must stop.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-rust-silver:dev}
TARGET_DIR=${TARGET_DIR:-${CARGO_TARGET_DIR:-$PWD/target}}
VENV=${TEST_VENV:-$TARGET_DIR/test-venv}
BUCKET=${TEST_S3_BUCKET:-rust-silver-test}
PREFIX=e2e/$$
OUT=$(mktemp -d)
export AWS_ACCESS_KEY_ID=${TEST_AWS_ACCESS_KEY_ID:-test} AWS_SECRET_ACCESS_KEY=${TEST_AWS_SECRET_ACCESS_KEY:-test}

MOTO_PID=""
cleanup() {
  if [ -n "$MOTO_PID" ]; then kill "$MOTO_PID" 2>/dev/null || true; wait "$MOTO_PID" 2>/dev/null || true; fi
  # The image runs as uid 65532: only root can remove what it wrote.
  docker run --rm -v "$OUT:/out" busybox:1.36 rm -rf /out/lake >/dev/null 2>&1 || true
  rm -rf "$OUT" 2>/dev/null || true
}
trap cleanup EXIT

mkdir -p "$TARGET_DIR"
# The CI Rust cache restores target/ only partly: a venv can come back without its packages.
if ! "$VENV/bin/python" -c "import pyarrow, moto, boto3" 2>/dev/null; then
  python3 -m venv --clear "$VENV" && "$VENV/bin/pip" install --quiet "pyarrow>=15" "moto[server]>=5" boto3
fi
if [ -z "${TEST_S3_ENDPOINT:-}" ]; then
  PORT=${TEST_MOTO_PORT:-9105}
  "$VENV/bin/moto_server" -H 127.0.0.1 -p "$PORT" >"$TARGET_DIR/moto-e2e.log" 2>&1 &
  MOTO_PID=$!; TEST_S3_ENDPOINT="http://127.0.0.1:$PORT"
  for _ in $(seq 50); do curl -sf "$TEST_S3_ENDPOINT" >/dev/null && break; sleep 0.2; done
fi
"$VENV/bin/python" -I tests/s3_bucket.py "$TEST_S3_ENDPOINT" "$BUCKET"

mkdir -p "$OUT/lake"
"$VENV/bin/python" -I tests/e2e_data.py write "$OUT" "$TEST_S3_ENDPOINT" "$BUCKET" "$PREFIX"
chmod -R a+rwX "$OUT/lake"
cp examples/orders.yaml "$OUT/orders.yaml"; chmod 755 "$OUT"; chmod 644 "$OUT/orders.yaml"

run() { docker run --rm --network host -v "$OUT/lake:/lake" -v "$OUT/orders.yaml:/jobs/orders.yaml:ro" \
          -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_EC2_METADATA_DISABLED=true "$IMAGE" "$@"; }

echo "== examples/orders.yaml -> local lake"
run --job /jobs/orders.yaml | tail -1 | tee "$OUT/local.json"

s3_job() { # $1: the target name, $2: more keys of "quality"
  local s3="{\"endpoint_url\":\"$TEST_S3_ENDPOINT\",\"allow_http\":true}"
  cat <<JSON
{"version": 1,
 "source": {"path": "s3://$BUCKET/$PREFIX/bronze", "s3": $s3},
 "transform": {"rename": {"NumPedido": "order_id"}, "cast": {"order_id": "bigint"}},
 "quality": {"on_cast_error": "drop", "rules": [{"type": "not_null", "columns": ["order_id"], "action": "drop"}]$2},
 "target": {"path": "s3://$BUCKET/$PREFIX/$1", "partition_by": ["Pago"], "s3": $s3}}
JSON
}
echo "== bronze on S3 -> silver on S3"
run --job-json "$(s3_job silver "")" | tail -1 | tee "$OUT/s3.json"
echo "== a quality gate -> exit 1, nothing written"
set +e; run --job-json "$(s3_job gated ', "max_rejected_rows": 0')" >"$OUT/gated.out"; code=$?; set -e
tail -1 "$OUT/gated.out" | tee "$OUT/gated.json"
[ "$code" -eq 1 ] || { echo "expected exit 1 from the quality gate, got $code"; exit 1; }

"$VENV/bin/python" -I tests/e2e_data.py check "$OUT" "$TEST_S3_ENDPOINT" "$BUCKET" "$PREFIX"
