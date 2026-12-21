#!/usr/bin/env bash
# Integration tests: real PostgreSQL / MySQL (TEST_PG_* / TEST_MYSQL_*) and S3.
# If TEST_S3_ENDPOINT is unset, a moto server is started on TEST_MOTO_PORT (default 9103)
# and stopped at the end. A Python venv with pyarrow (independent Parquet reader), moto and
# boto3 is created under $TARGET_DIR/test-venv on first use.
set -euo pipefail
cd "$(dirname "$0")/.."

TARGET_DIR=${TARGET_DIR:-${CARGO_TARGET_DIR:-$PWD/target}}
CARGO=${CARGO:-cargo}
JOBS=${CARGO_JOBS:+-j $CARGO_JOBS}
VENV=${TEST_VENV:-$TARGET_DIR/test-venv}
export AWS_ACCESS_KEY_ID=${TEST_AWS_ACCESS_KEY_ID:-test}
export AWS_SECRET_ACCESS_KEY=${TEST_AWS_SECRET_ACCESS_KEY:-test}
export AWS_REGION=${AWS_REGION:-us-east-1}
export TEST_S3_BUCKET=${TEST_S3_BUCKET:-rust-bronze-test}

# The CI Rust cache restores target/ only partly: a venv can come back without its packages.
if ! "$VENV/bin/python" -c "import pyarrow, moto, boto3" 2>/dev/null; then
  python3 -m venv --clear "$VENV"
  "$VENV/bin/pip" install --quiet "pyarrow>=15" "moto[server]>=5" boto3
fi
export TEST_PYTHON="$VENV/bin/python"

MOTO_PID=""
cleanup() { if [ -n "$MOTO_PID" ]; then kill "$MOTO_PID" 2>/dev/null || true; wait "$MOTO_PID" 2>/dev/null || true; fi; }
trap cleanup EXIT

if [ -z "${TEST_S3_ENDPOINT:-}" ]; then
  PORT=${TEST_MOTO_PORT:-9103}
  "$VENV/bin/moto_server" -H 127.0.0.1 -p "$PORT" >"$TARGET_DIR/moto.log" 2>&1 &
  MOTO_PID=$!
  export TEST_S3_ENDPOINT="http://127.0.0.1:$PORT"
  for _ in $(seq 50); do
    curl -sf "$TEST_S3_ENDPOINT" >/dev/null 2>&1 && break
    sleep 0.2
  done
  echo "started moto at $TEST_S3_ENDPOINT (pid $MOTO_PID)"
fi
"$TEST_PYTHON" -I tests/s3_bucket.py "$TEST_S3_ENDPOINT" "$TEST_S3_BUCKET"

$CARGO test $JOBS --locked --test integration -- --ignored --test-threads 2 "$@"
