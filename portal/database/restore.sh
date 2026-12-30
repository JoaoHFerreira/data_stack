#!/usr/bin/env bash
# restore.sh FILE: puts a backup into a database that users.sql has just made. All of it or nothing: when the tables of
# the portal are there already, it changes nothing. README.md says what has to happen before the portal opens again.
set -euo pipefail
file="${1:?usage: restore.sh FILE}"
pg_restore --username portal_owner --dbname portal --single-transaction --exit-on-error "$file"
