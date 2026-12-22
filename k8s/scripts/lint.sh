#!/usr/bin/env bash
# make lint: for every chart and every values file (values.yaml, values-local.yaml,
# values-aws.yaml): helm lint --strict, then helm template | kubeconform -strict against the
# Kubernetes schemas of K8S_VERSION and the schemas of the Strimzi and Prometheus CRDs. Also checks that the
# kafka chart's copy of cdc/connectors is up to date.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HERE/.bin:$PATH"
K8S_VERSION="${K8S_VERSION:-1.34.1}"
CACHE="$HERE/.cache/kubeconform"; mkdir -p "$CACHE"
OUT="$HERE/.out/rendered"; rm -rf "$OUT"; mkdir -p "$OUT"
charts=("$@"); [[ ${#charts[@]} -eq 0 ]] && charts=(pipeline-runtime minio oltp-simulator kafka cdc-applier airflow trino metabase processor-job observability)

"$HERE/scripts/sync-connectors.sh" --check
"$HERE/scripts/crd-schemas.sh"

fail=0; lints=0; resources=0
for chart in "${charts[@]}"; do
  dir="$HERE/charts/$chart"
  ns="$(python3 -I -c 'import sys,yaml; print((yaml.safe_load(open(sys.argv[1])).get("annotations") or {}).get("data-stack.io/namespace","default"))' "$dir/Chart.yaml")"
  for vf in values.yaml values-local.yaml values-aws.yaml; do
    args=(-f "$dir/values.yaml"); [[ $vf != values.yaml ]] && args+=(-f "$dir/$vf")
    if ! helm lint --strict "$dir" "${args[@]}" --namespace "$ns" >"$OUT/lint.log" 2>&1; then
      cat "$OUT/lint.log"; echo "FAIL helm lint $chart ($vf)"; fail=1; continue
    fi
    lints=$((lints+1))
    file="$OUT/$chart-${vf%.yaml}.yaml"
    helm template "$chart" "$dir" "${args[@]}" --namespace "$ns" > "$file"
    if ! kubeconform -strict -summary -output text -kubernetes-version "$K8S_VERSION" -cache "$CACHE" \
        -schema-location default \
        -schema-location "$HERE/.cache/schemas/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
        -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
        "$file" > "$OUT/kc.log" 2>&1; then
      cat "$OUT/kc.log"; echo "FAIL kubeconform $chart ($vf)"; fail=1; continue
    fi
    n="$(grep -o 'Valid: [0-9]*' "$OUT/kc.log" | grep -o '[0-9]*')"; resources=$((resources+n))
    echo "ok   $chart ($vf): helm lint, kubeconform $n resources"
  done
done
echo "summary: $lints helm lint runs, $resources resources valid (kubeconform -strict, Kubernetes $K8S_VERSION)"
exit $fail
