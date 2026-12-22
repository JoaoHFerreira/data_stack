#!/usr/bin/env bash
# Print the commit of the last successful push run of a workflow on main, or nothing if there is none.
#
# CI and CD compare with that commit, not with the previous push: a run that failed, or that GitHub
# dropped from the queue because a newer push was waiting, tested and published nothing.
#
# Usage: ci/scripts/last-successful-run.sh WORKFLOW_FILE     (in a checkout with full history)
# Environment: GITHUB_REPOSITORY, GH_TOKEN (actions: read)
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 WORKFLOW_FILE" >&2; exit 2; }
workflow="$1"

# event=push: a manual run may have covered only some components.
sha="$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${workflow}/runs?branch=main&event=push&status=success&per_page=1" \
  --jq '.workflow_runs[0].head_sha // empty')"
if [[ -z "${sha}" ]]; then
  echo "last-successful-run: no successful run of ${workflow} yet" >&2
elif ! git merge-base --is-ancestor "${sha}" HEAD; then
  echo "last-successful-run: ${sha} is not in the history of HEAD" >&2
else
  echo "${sha}"
fi
