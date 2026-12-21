#!/usr/bin/env bash
# Tag and push locally built images to one or more registries.
#
# Usage: ci/scripts/publish-images.sh <refs-file>
#   <refs-file>  local references from build-images.sh, one per line
#                (<build registry>/<image>:<build tag>)
# Environment:
#   TARGET_REGISTRIES  space-separated, e.g. "ghcr.io/acme/data-stack 1234.dkr.ecr.us-east-1.amazonaws.com/data-stack-dev"
#   TAGS               space-separated tags, e.g. "<sha> main" or "1.4.0 1.4 1 latest"
#   PUSH_RETRY_SECONDS first wait between push attempts, doubled each time (default 5)
# Prints one JSON object per pushed image and registry:
#   {"image": "duckdb-bronze", "name": "<registry>/duckdb-bronze", "digest": "sha256:..."}
# and, with $GITHUB_OUTPUT set, writes subjects=<JSON list of those objects>.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <refs-file>" >&2; exit 2; }
[[ -n "${TARGET_REGISTRIES:-}" ]] || { echo "publish-images: TARGET_REGISTRIES is empty" >&2; exit 2; }
[[ -n "${TAGS:-}" ]] || { echo "publish-images: TAGS is empty" >&2; exit 2; }

PUSH_ATTEMPTS=4

# GHCR sometimes answers "unknown blob" to one of several images pushed at the same time.
# A push is safe to repeat: the content, and so the digest, is the same.
push_with_retries() {
  local delay="${PUSH_RETRY_SECONDS:-5}" attempt
  for ((attempt = 1; attempt <= PUSH_ATTEMPTS; attempt++)); do
    if docker push --quiet "$1" >&2; then return 0; fi
    if ((attempt < PUSH_ATTEMPTS)); then
      echo "publish-images: push of $1 failed (attempt ${attempt}/${PUSH_ATTEMPTS}), retrying in ${delay}s" >&2
      sleep "${delay}"
      delay=$((delay * 2))
    fi
  done
  echo "publish-images: could not push $1" >&2
  return 1
}

subjects=()
while IFS= read -r ref; do
  [[ -z "${ref}" ]] && continue
  base="${ref%:*}"
  image="${base##*/}"
  for registry in ${TARGET_REGISTRIES}; do
    name="${registry}/${image}"
    for tag in ${TAGS}; do
      docker tag "${ref}" "${name}:${tag}"
      push_with_retries "${name}:${tag}"
    done
    first_tag="${TAGS%% *}"
    digest="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "${name}:${first_tag}" \
      | grep "^${name}@" | head -n1 | cut -d@ -f2)"
    [[ -n "${digest}" ]] || { echo "publish-images: no digest for ${name}" >&2; exit 1; }
    subjects+=("{\"image\":\"${image}\",\"name\":\"${name}\",\"digest\":\"${digest}\"}")
    echo "${subjects[-1]}"
  done
done <"$1"

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  joined="$(IFS=,; echo "${subjects[*]-}")"
  echo "subjects=[${joined}]" >>"${GITHUB_OUTPUT}"
fi
