#!/usr/bin/env bash
# The query of the Airflow exporter on waiting pipelines (PipelineBehindTables), on the metadata database that the
# pinned Airflow makes. Two containers on a network of their own; both are removed at the end. Needs Docker.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHART="$HERE/charts/observability"
AIRFLOW_IMAGE="${AIRFLOW_IMAGE:-apache/airflow:2.11.0}"
POSTGRES_IMAGE="${POSTGRES_IMAGE:-postgres:16}"
NAME="exporter-queries-$$"

cleanup() {
  docker rm --force --volumes "$NAME" >/dev/null 2>&1 || true
  docker network rm "$NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$NAME" >/dev/null
docker run --detach --name "$NAME" --network "$NAME" \
  --env POSTGRES_USER=airflow --env POSTGRES_PASSWORD=test --env POSTGRES_DB=airflow "$POSTGRES_IMAGE" >/dev/null
# Over TCP: while the database is being made, the server only listens on its socket.
for _ in $(seq 60); do
  docker exec "$NAME" pg_isready --quiet --host 127.0.0.1 --username airflow && break
  sleep 1
done

docker run --rm --network "$NAME" --entrypoint bash \
  --env "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=postgresql+psycopg2://airflow:test@$NAME:5432/airflow" \
  --env AIRFLOW__CORE__LOAD_EXAMPLES=False \
  --volume "$CHART/files/sql-exporter/airflow-exporter.yml:/test/airflow-exporter.yml:ro" \
  --volume "$HERE/scripts/test_queries.py:/test/test_queries.py:ro" \
  "$AIRFLOW_IMAGE" -c 'airflow db migrate >/tmp/migrate.log 2>&1 || { cat /tmp/migrate.log; exit 1; }
    python -W ignore /test/test_queries.py /test/airflow-exporter.yml'
