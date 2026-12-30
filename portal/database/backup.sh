#!/usr/bin/env bash
# backup.sh FILE: the whole schema of the portal in one file. It has names of people in it: only its owner may read it.
# The database comes from PGHOST, PGPORT and PGPASSWORD, as for every program of PostgreSQL.
set -euo pipefail
file="${1:?usage: backup.sh FILE}"
[[ ! -e "$file" ]] || { echo "backup.sh: $file is there already" >&2; exit 1; }
umask 077
trap 'rm -f "$file.part"' EXIT
pg_dump --username portal_owner --dbname portal --schema portal --format custom --file "$file.part"
# Only a whole backup gets the name.
mv "$file.part" "$file"
