#!/usr/bin/env bash
# S3 integration tests (tests/integration.rs). If TEST_S3_ENDPOINT is unset, a moto server
# is started on a free port (or TEST_MOTO_PORT) and stopped at the end; the bucket
# TEST_S3_BUCKET is created either way. A Python venv with moto and boto3 is created
# under $TARGET_DIR/test-venv on first use (TEST_VENV to reuse another one).
set -euo pipefail
cd "$(dirname "$0")/.."

TARGET_DIR=${TARGET_DIR:-${CARGO_TARGET_DIR:-$PWD/target}}
CARGO=${CARGO:-cargo}
JOBS=${CARGO_JOBS:+-j $CARGO_JOBS}
VENV=${TEST_VENV:-$TARGET_DIR/test-venv}
if [ -z "${TEST_S3_ENDPOINT:-}" ]; then
  # our own moto: use test keys (CI passes real AWS_* keys together with TEST_S3_ENDPOINT)
  export AWS_ACCESS_KEY_ID=${TEST_AWS_ACCESS_KEY_ID:-test}
  export AWS_SECRET_ACCESS_KEY=${TEST_AWS_SECRET_ACCESS_KEY:-test}
fi
export AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID:-test}
export AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY:-test}
export AWS_REGION=${AWS_REGION:-us-east-1}
export AWS_EC2_METADATA_DISABLED=true
export TEST_S3_BUCKET=${TEST_S3_BUCKET:-rust-silver-test}

mkdir -p "$TARGET_DIR"
# The CI Rust cache restores target/ only partly: a venv can come back without its packages.
if ! "$VENV/bin/python" -c "import moto, boto3" 2>/dev/null; then
  python3 -m venv --clear "$VENV"
  "$VENV/bin/pip" install --quiet "moto[server]>=5" boto3
fi

MOTO_PID=""
cleanup() { if [ -n "$MOTO_PID" ]; then kill "$MOTO_PID" 2>/dev/null || true; wait "$MOTO_PID" 2>/dev/null || true; fi; }
trap cleanup EXIT

if [ -z "${TEST_S3_ENDPOINT:-}" ]; then
  PORT=${TEST_MOTO_PORT:-$("$VENV/bin/python" -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')}
  "$VENV/bin/moto_server" -H 127.0.0.1 -p "$PORT" >"$TARGET_DIR/moto.log" 2>&1 &
  MOTO_PID=$!
  export TEST_S3_ENDPOINT="http://127.0.0.1:$PORT"
  for _ in $(seq 100); do
    "$VENV/bin/python" -I -c 'import socket, sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), 0.2)' "$PORT" 2>/dev/null && break
    sleep 0.2
  done
  echo "started moto at $TEST_S3_ENDPOINT (pid $MOTO_PID)"
fi
"$VENV/bin/python" -I tests/s3_bucket.py "$TEST_S3_ENDPOINT" "$TEST_S3_BUCKET"

$CARGO test $JOBS --locked --test integration -- --ignored --test-threads 2 "$@"
