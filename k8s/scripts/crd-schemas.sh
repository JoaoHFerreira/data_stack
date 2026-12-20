#!/usr/bin/env bash
# Generate strict kubeconform JSON schemas for the Strimzi CRDs of the pinned operator chart
# (charts/kafka/charts/strimzi-kafka-operator-*.tgz) into .cache/schemas/<group>/<kind>_<version>.json,
# with kubeconform's own openapi2jsonschema.py (pinned by sha256). Same layout as (all Strimzi CRDs are kafka.strimzi.io except StrimziPodSet, unused here)
# datreeio/CRDs-catalog, which is the fallback location in scripts/lint.sh.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$HERE/.cache/schemas"
TOOL="$HERE/.bin/openapi2jsonschema.py"
TOOL_URL="https://raw.githubusercontent.com/yannh/kubeconform/v0.7.0/scripts/openapi2jsonschema.py"
TOOL_SHA256="d145babfbb765004030764e1b4e518bfb7a4bd7f111691a08fa57983b81881f3"
TGZ="$(ls "$HERE"/charts/kafka/charts/strimzi-kafka-operator-*.tgz 2>/dev/null | head -1 || true)"
[[ -n "$TGZ" ]] || { echo "Strimzi chart missing: run make deps" >&2; exit 1; }
STAMP="$OUT/.source"
if [[ -f "$STAMP" && "$(cat "$STAMP")" == "$(basename "$TGZ")" ]]; then exit 0; fi
mkdir -p "$HERE/.bin"
if ! echo "$TOOL_SHA256  $TOOL" | sha256sum -c --quiet - 2>/dev/null; then
  curl -fsSL --retry 3 -o "$TOOL" "$TOOL_URL"
  echo "$TOOL_SHA256  $TOOL" | sha256sum -c --quiet -
fi
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
tar -xzf "$TGZ" -C "$WORK"
rm -rf "$OUT/kafka.strimzi.io" "$OUT/core.strimzi.io" && mkdir -p "$OUT"
( cd "$OUT" && mkdir -p kafka.strimzi.io && cd kafka.strimzi.io && FILENAME_FORMAT='{kind}_{version}' python3 -I "$TOOL" "$WORK"/*/crds/*.yaml >/dev/null )
echo "$(basename "$TGZ")" > "$STAMP"
echo "CRD schemas: $(find "$OUT" -name '*.json' | wc -l) files in $OUT" >&2
