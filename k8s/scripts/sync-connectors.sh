#!/usr/bin/env bash
# Copy the Debezium connector templates and instances of cdc/connectors into the kafka
# chart (Helm can only read files inside a chart). cdc/ is the source of truth.
#   scripts/sync-connectors.sh          # copy
#   scripts/sync-connectors.sh --check  # exit 1 if the chart copy is out of date (make lint)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$HERE/../cdc/connectors"
DST="$HERE/charts/kafka/files/connectors"
if [[ ! -d "$SRC/templates" ]]; then echo "no $SRC/templates: nothing to sync" >&2; exit 0; fi
if [[ "${1:-}" == "--check" ]]; then
  diff -r "$SRC/templates" "$DST/templates" && diff -r "$SRC/instances" "$DST/instances" \
    || { echo "charts/kafka/files/connectors is out of date: run make sync-connectors" >&2; exit 1; }
  exit 0
fi
rm -rf "$DST" && mkdir -p "$DST"
cp -r "$SRC/templates" "$SRC/instances" "$DST/"
echo "synced $SRC -> $DST"
