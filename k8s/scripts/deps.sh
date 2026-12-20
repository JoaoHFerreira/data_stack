#!/usr/bin/env bash
# Fetch the dependencies of every chart (or of the charts given) into charts/<chart>/charts/.
#   - file://../common   -> `helm package` of the local library chart
#   - remote (https://)  -> the archive pinned in scripts/deps.lock, checksum verified
# Equivalent to `helm dependency build` for each chart, without needing the Helm
# repositories. Idempotent: an archive already present with the right checksum is kept.
#
#   scripts/deps.sh                 # all charts
#   scripts/deps.sh airflow kafka   # some charts
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${BIN_DIR:-$HERE/.bin}"
HELM="${HELM:-$BIN_DIR/helm}"
[[ -x "$HELM" ]] || HELM="$(command -v helm)" || { echo "helm not found: run make tools" >&2; exit 1; }
LOCK="$HERE/scripts/deps.lock"

log() { printf '\033[1m[deps]\033[0m %s\n' "$*" >&2; }

checksum_ok() { # checksum_ok <file> <algo:sum>
  local algo="${2%%:*}" sum="${2#*:}"
  [[ -f "$1" ]] && echo "$sum  $1" | "${algo}sum" -c --quiet - >/dev/null 2>&1
}

charts=("$@")
if [[ ${#charts[@]} -eq 0 ]]; then
  for d in "$HERE"/charts/*/; do charts+=("$(basename "$d")"); done
fi

for chart in "${charts[@]}"; do
  dir="$HERE/charts/$chart"
  [[ -f "$dir/Chart.yaml" ]] || { echo "no chart $chart" >&2; exit 1; }
  # name|version|repository of each dependency (yq is not required: plain Python)
  mapfile -t deps < <(python3 -I -c '
import sys, yaml
for d in (yaml.safe_load(open(sys.argv[1])) or {}).get("dependencies") or []:
    print("|".join([d["name"], str(d["version"]), d.get("repository", "")]))
' "$dir/Chart.yaml")
  [[ ${#deps[@]} -eq 0 ]] && continue
  mkdir -p "$dir/charts"
  for dep in "${deps[@]}"; do
    IFS='|' read -r name version repo <<<"$dep"
    if [[ "$repo" == file://* ]]; then
      src="$(cd "$dir" && cd "${repo#file://}" && pwd)"
      rm -f "$dir/charts/$(basename "$src")"-*.tgz "$dir/charts/data-stack-common"-*.tgz
      "$HELM" package "$src" -d "$dir/charts" >/dev/null
      log "$chart: $name $version (packaged from ${repo#file://})"
      continue
    fi
    line="$(awk -v n="$name" -v v="$version" '$1==n && $2==v {print $3" "$4}' "$LOCK")"
    if [[ -z "$line" ]]; then
      log "$chart: $name $version not in deps.lock, falling back to helm dependency build"
      "$HELM" dependency build "$dir"
      continue
    fi
    read -r url sum <<<"$line"
    target="$dir/charts/$name-$version.tgz"
    if checksum_ok "$target" "$sum"; then
      log "$chart: $name $version (cached)"
      continue
    fi
    tmp="$(mktemp)"
    curl -fsSL --retry 3 --retry-delay 2 -o "$tmp" "$url"
    checksum_ok "$tmp" "$sum" || { rm -f "$tmp"; echo "checksum mismatch for $url" >&2; exit 1; }
    mv "$tmp" "$target"
    log "$chart: $name $version (downloaded)"
  done
done
