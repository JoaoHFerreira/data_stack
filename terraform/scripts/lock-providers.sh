#!/usr/bin/env bash
# Regenerate every .terraform.lock.hcl (modules and envs) with hashes for LOCK_PLATFORMS.
#   scripts/lock-providers.sh                 # from the public registry (laptop, CI)
#   scripts/lock-providers.sh --fs-mirror DIR # offline, from scripts/mirror-providers.sh
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${here}/versions.env"
root="$(cd "${here}/.." && pwd)"
extra=()
if [[ "${1:-}" == "--fs-mirror" ]]; then extra=(-fs-mirror="$2"); fi
platforms=(); for p in ${LOCK_PLATFORMS}; do platforms+=(-platform="$p"); done
for dir in "${root}"/modules/*/ "${root}"/envs/*/; do
  echo "lock ${dir#"${root}"/}" >&2
  (cd "${dir}" && terraform init -backend=false -input=false >/dev/null && \
    terraform providers lock "${extra[@]}" "${platforms[@]}" >/dev/null)
done
