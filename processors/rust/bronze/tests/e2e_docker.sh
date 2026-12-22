#!/usr/bin/env bash
# End-to-end: run the IMAGE (default rust-bronze:dev) with --network host against the
# TEST_PG_* / TEST_MYSQL_* databases, writing to a mounted local directory and to S3
# (TEST_S3_ENDPOINT, or a moto started here on TEST_MOTO_PORT, default 9103).
# Creates and drops rust_bronze_e2e_* databases. Needs psql and mysql clients.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-rust-bronze:dev}
TARGET_DIR=${TARGET_DIR:-${CARGO_TARGET_DIR:-$PWD/target}}
VENV=${TEST_VENV:-$TARGET_DIR/test-venv}
PG_HOST=${TEST_PG_HOST:-localhost}; PG_PORT=${TEST_PG_PORT:-5432}
PG_USER=${TEST_PG_USER:-test}; PG_PASSWORD=${TEST_PG_PASSWORD:-test}
MY_HOST=${TEST_MYSQL_HOST:-127.0.0.1}; MY_PORT=${TEST_MYSQL_PORT:-3306}
MY_USER=${TEST_MYSQL_USER:-test}; MY_PASSWORD=${TEST_MYSQL_PASSWORD:-test}
BUCKET=${TEST_S3_BUCKET:-rust-bronze-test}
DB=rust_bronze_e2e_$$
OUT=$(mktemp -d)
export AWS_ACCESS_KEY_ID=${TEST_AWS_ACCESS_KEY_ID:-test} AWS_SECRET_ACCESS_KEY=${TEST_AWS_SECRET_ACCESS_KEY:-test}

psql_() { PGPASSWORD=$PG_PASSWORD psql -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -v ON_ERROR_STOP=1 -q "$@"; }
mysql_() { MYSQL_PWD=$MY_PASSWORD mysql -h "$MY_HOST" -P "$MY_PORT" -u "$MY_USER" "$@"; }
MOTO_PID=""
cleanup() {
  psql_ -d postgres -c "DROP DATABASE IF EXISTS $DB WITH (FORCE)" || true
  mysql_ -e "DROP DATABASE IF EXISTS $DB" || true
  [ -n "$MOTO_PID" ] && { kill "$MOTO_PID" 2>/dev/null || true; wait "$MOTO_PID" 2>/dev/null || true; }
  docker run --rm -v "$OUT:/out" --entrypoint "" busybox:1.36 rm -rf /out/lake >/dev/null 2>&1 || true
  rm -rf "$OUT" 2>/dev/null || true
}
trap cleanup EXIT

# The CI Rust cache restores target/ only partly: a venv can come back without its packages.
if ! "$VENV/bin/python" -c "import pyarrow, moto, boto3" 2>/dev/null; then
  python3 -m venv --clear "$VENV" && "$VENV/bin/pip" install --quiet "pyarrow>=15" "moto[server]>=5" boto3
fi
if [ -z "${TEST_S3_ENDPOINT:-}" ]; then
  "$VENV/bin/moto_server" -H 127.0.0.1 -p "${TEST_MOTO_PORT:-9103}" >"$TARGET_DIR/moto-e2e.log" 2>&1 &
  MOTO_PID=$!; TEST_S3_ENDPOINT="http://127.0.0.1:${TEST_MOTO_PORT:-9103}"
  for _ in $(seq 50); do curl -sf "$TEST_S3_ENDPOINT" >/dev/null && break; sleep 0.2; done
fi
"$VENV/bin/python" -I tests/s3_bucket.py "$TEST_S3_ENDPOINT" "$BUCKET"

psql_ -d postgres -c "CREATE DATABASE $DB"
psql_ -d "$DB" -c "CREATE TABLE public.orders AS SELECT g AS id, (g % 7)::numeric(10,2) * 1.5 AS amount,
  now() - g * interval '1 hour' AS created_at, (ARRAY['BR','US','PT'])[1 + g % 3] AS country,
  jsonb_build_object('n', g) AS doc FROM generate_series(1, 100000) g"
mysql_ -e "CREATE DATABASE $DB; CREATE TABLE $DB.customers (id INT PRIMARY KEY, name VARCHAR(40), vip TINYINT(1), since DATETIME(3), balance DECIMAL(14,2));
  INSERT INTO $DB.customers VALUES (1,'Ana',1,'2024-01-01 10:00:00.5',10.10),(2,'Bruno',0,'2024-02-01 11:00:00',-3.50),(3,'Clara',NULL,NULL,NULL);"

mkdir -p "$OUT/lake" && chmod 777 "$OUT/lake"
run() { docker run --rm --network host -v "$OUT/lake:/lake" -e SOURCE_DB_PASSWORD="$1" \
          -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY "$IMAGE" --job-json "$2"; }

echo "== postgres -> local (partitioned)"
run "$PG_PASSWORD" "{\"version\":1,\"source\":{\"type\":\"postgres\",\"host\":\"$PG_HOST\",\"port\":$PG_PORT,\"database\":\"$DB\",\"user\":\"$PG_USER\",\"password_env\":\"SOURCE_DB_PASSWORD\",\"table\":\"public.orders\",\"fetch_size\":20000},\"target\":{\"path\":\"/lake/bronze/sales/orders\",\"partition_by\":[\"country\"],\"compression\":\"zstd\"}}" | tail -1 | tee "$OUT/pg.json"
echo "== mysql -> s3"
run "$MY_PASSWORD" "{\"version\":1,\"source\":{\"type\":\"mysql\",\"host\":\"$MY_HOST\",\"port\":$MY_PORT,\"database\":\"$DB\",\"user\":\"$MY_USER\",\"password_env\":\"SOURCE_DB_PASSWORD\",\"table\":\"customers\"},\"target\":{\"path\":\"s3://$BUCKET/e2e/$DB/customers\",\"s3\":{\"endpoint_url\":\"$TEST_S3_ENDPOINT\",\"allow_http\":true}}}" | tail -1 | tee "$OUT/my.json"
echo "== invalid job -> exit 2"
set +e; run x '{"version":1,"source":{}}' >/dev/null 2>&1; code=$?; set -e
[ "$code" -eq 2 ] || { echo "expected exit 2, got $code"; exit 1; }

"$VENV/bin/python" -I - "$OUT" "$TEST_S3_ENDPOINT" "$BUCKET" "$DB" <<'PY'
import json, sys, boto3
import pyarrow.dataset as ds, pyarrow.parquet as pq, pyarrow as pa
out, endpoint, bucket, db = sys.argv[1:]
pg = json.load(open(f"{out}/pg.json")); my = json.load(open(f"{out}/my.json"))
assert pg["rows"] == 100000 and my["rows"] == 3, (pg, my)
t = ds.dataset(f"{out}/lake/bronze/sales/orders", format="parquet", partitioning="hive").to_table()
assert t.num_rows == 100000 and set(t.column("country").to_pylist()) == {"BR", "US", "PT"}
assert t.schema.field("created_at").type == pa.timestamp("us", tz="UTC"), t.schema
s3 = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1")
keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=f"e2e/{db}/customers/")["Contents"]]
assert len(keys) == 1 and keys[0].endswith(my["files"][0]), keys
# From a file, not from io.BytesIO: a thread of pyarrow may let go of the Python object after Python has ended,
# and then the process aborts ("terminate called without an active exception") or never ends.
s3.download_file(bucket, keys[0], f"{out}/customers.parquet")
c = pq.read_table(f"{out}/customers.parquet")
assert c.schema.field("vip").type == pa.bool_() and c.schema.field("balance").type == pa.decimal128(14, 2), c.schema
print("e2e OK:", pg["rows"], "rows in", len(pg["files"]), "files (postgres, local);", my["rows"], "rows on S3 (mysql)")
PY
