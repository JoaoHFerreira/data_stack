#!/usr/bin/env bash
# Generate strict kubeconform JSON schemas for the CRDs of the pinned Strimzi and Prometheus operator
# charts (charts/*/charts/*.tgz) into .cache/schemas/<group>/<kind>_<version>.json, with kubeconform's
# own openapi2jsonschema.py (pinned by sha256). Same layout as datreeio/CRDs-catalog, which is the
# fallback location in scripts/lint.sh. All Strimzi CRDs are kafka.strimzi.io except StrimziPodSet,
# unused here.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$HERE/.cache/schemas"
TOOL="$HERE/.bin/openapi2jsonschema.py"
TOOL_URL="https://raw.githubusercontent.com/yannh/kubeconform/v0.7.0/scripts/openapi2jsonschema.py"
TOOL_SHA256="d145babfbb765004030764e1b4e518bfb7a4bd7f111691a08fa57983b81881f3"
# <group> <chart archive> <CRD files inside it>
SOURCES=(
  "kafka.strimzi.io kafka/charts/strimzi-kafka-operator-*.tgz */crds/*.yaml"
  "monitoring.coreos.com observability/charts/kube-prometheus-stack-*.tgz */charts/crds/crds/*.yaml"
)

archive() { # archive <pattern below charts/>
  local found; found="$(compgen -G "$HERE/charts/$1" | head -1 || true)"
  [[ -n "$found" ]] || { echo "$1 missing: run make deps" >&2; exit 1; }
  echo "$found"
}

names=""
for source in "${SOURCES[@]}"; do read -r _ tgz _ <<<"$source"; names+="$(basename "$(archive "$tgz")") "; done
STAMP="$OUT/.source"
if [[ -f "$STAMP" && "$(cat "$STAMP")" == "$names" ]]; then exit 0; fi
mkdir -p "$HERE/.bin"
if ! echo "$TOOL_SHA256  $TOOL" | sha256sum -c --quiet - 2>/dev/null; then
  curl -fsSL --retry 3 -o "$TOOL" "$TOOL_URL"
  echo "$TOOL_SHA256  $TOOL" | sha256sum -c --quiet -
fi
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
rm -rf "$OUT"
for source in "${SOURCES[@]}"; do
  read -r group tgz crds <<<"$source"
  mkdir -p "$WORK/$group" "$OUT/$group"
  tar -xzf "$(archive "$tgz")" -C "$WORK/$group"
  # shellcheck disable=SC2086 # the pattern has to expand
  ( cd "$OUT/$group" && FILENAME_FORMAT='{kind}_{version}' python3 -I "$TOOL" "$WORK/$group"/$crds >/dev/null )
done
echo "$names" > "$STAMP"
echo "CRD schemas: $(find "$OUT" -name '*.json' | wc -l) files in $OUT" >&2
