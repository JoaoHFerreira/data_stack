#!/usr/bin/env bash
# Print the commit of the last successful CD run on main, or nothing if there is none.
#
# CD builds what changed since that commit, not since the previous push: runs that failed, or
# that GitHub cancelled because a newer push was waiting, published nothing.
#
# Usage: ci/scripts/last-published.sh     (in a checkout with full history)
# Environment: GITHUB_REPOSITORY, GH_TOKEN (actions: read)
set -euo pipefail

# event=push: a manual run may have republished only some components.
sha="$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/cd.yml/runs?branch=main&event=push&status=success&per_page=1" \
  --jq '.workflow_runs[0].head_sha // empty')"
if [[ -z "${sha}" ]]; then
  echo "last-published: no successful CD run yet" >&2
elif ! git merge-base --is-ancestor "${sha}" HEAD; then
  echo "last-published: ${sha} is not in the history of HEAD" >&2
else
  echo "${sha}"
fi
