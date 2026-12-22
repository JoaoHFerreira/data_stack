#!/usr/bin/env bash
# Create or update the repository rulesets in ci/rulesets/*.json with the gh CLI.
# NOT run by CI: an admin runs it once (and after editing a ruleset):
#   ci/scripts/apply-rulesets.sh OWNER/REPO [--dry-run]
set -euo pipefail
usage="usage: $0 OWNER/REPO [--dry-run]"
repo="${1:?${usage}}"
dry="${2:-}"
# Anything else would be taken as "apply for real".
if [[ $# -gt 2 || (-n "${dry}" && "${dry}" != "--dry-run") ]]; then
  echo "${usage}" >&2
  exit 2
fi
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../rulesets" && pwd)"
for file in "${dir}"/*.json; do
  name="$(jq -r .name "${file}")"
  id="$(gh api "repos/${repo}/rulesets" --jq ".[] | select(.name == \"${name}\") | .id")"
  if [[ "${dry}" == "--dry-run" ]]; then
    action="create ruleset"
    [[ -z "${id}" ]] || action="update ruleset ${id}"
    echo "would ${action} '${name}' from ${file}"
  elif [[ -n "${id}" ]]; then
    gh api --method PUT "repos/${repo}/rulesets/${id}" --input "${file}" >/dev/null && echo "updated ${name}"
  else
    gh api --method POST "repos/${repo}/rulesets" --input "${file}" >/dev/null && echo "created ${name}"
  fi
done
