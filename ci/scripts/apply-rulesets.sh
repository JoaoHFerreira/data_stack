#!/usr/bin/env bash
# Create or update the repository rulesets in ci/rulesets/*.json with the gh CLI.
# NOT run by CI: an admin runs it once (and after editing a ruleset):
#   ci/scripts/apply-rulesets.sh OWNER/REPO [--dry-run]
set -euo pipefail
repo="${1:?usage: $0 OWNER/REPO [--dry-run]}"
dry="${2:-}"
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../rulesets" && pwd)"
for file in "${dir}"/*.json; do
  name="$(jq -r .name "${file}")"
  id="$(gh api "repos/${repo}/rulesets" --jq ".[] | select(.name == \"${name}\") | .id" 2>/dev/null || true)"
  if [[ "${dry}" == "--dry-run" ]]; then
    echo "would ${id:+update ruleset ${id}}${id:-create ruleset} '${name}' from ${file}"
  elif [[ -n "${id}" ]]; then
    gh api --method PUT "repos/${repo}/rulesets/${id}" --input "${file}" >/dev/null && echo "updated ${name}"
  else
    gh api --method POST "repos/${repo}/rulesets" --input "${file}" >/dev/null && echo "created ${name}"
  fi
done
