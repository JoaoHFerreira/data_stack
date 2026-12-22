#!/bin/bash
# Runs once, on the first start of an empty data volume (docker-entrypoint-initdb.d).
# Creates the CDC and read-only roles. Their table grants are (re)applied by
# `oltp-sim schema apply` (postgres.cdc.grant_select_to), because tables come later.
# catalog_reader (the data portal) gets none: pg_catalog shows every user the names of tables and columns.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v dbz_pw="${OLTP_DEBEZIUM_PASSWORD:?}" -v reader_pw="${OLTP_READER_PASSWORD:?}" \
  -v catalog_pw="${OLTP_CATALOG_READER_PASSWORD:?}" -v db="$POSTGRES_DB" <<'SQL'
CREATE ROLE debezium WITH LOGIN REPLICATION PASSWORD :'dbz_pw';
CREATE ROLE bronze_reader WITH LOGIN PASSWORD :'reader_pw';
CREATE ROLE catalog_reader WITH LOGIN PASSWORD :'catalog_pw';
GRANT CONNECT ON DATABASE :"db" TO debezium, bronze_reader, catalog_reader;
SQL
