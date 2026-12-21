#!/usr/bin/env bash
# Tag and push locally built images to one or more registries.
#
# Usage: ci/scripts/publish-images.sh <refs-file>
#   <refs-file>  local references from build-images.sh, one per line
#                (<build registry>/<image>:<build tag>)
# Environment:
#   TARGET_REGISTRIES  space-separated, e.g. "ghcr.io/acme/data-stack 1234.dkr.ecr.us-east-1.amazonaws.com/data-stack-dev"
#   TAGS               space-separated tags, e.g. "<sha> main" or "1.4.0 1.4 1 latest"
# Prints one JSON object per pushed image and registry:
#   {"image": "duckdb-bronze", "name": "<registry>/duckdb-bronze", "digest": "sha256:..."}
# and, with $GITHUB_OUTPUT set, writes subjects=<JSON list of those objects>.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <refs-file>" >&2; exit 2; }
[[ -n "${TARGET_REGISTRIES:-}" ]] || { echo "publish-images: TARGET_REGISTRIES is empty" >&2; exit 2; }
[[ -n "${TAGS:-}" ]] || { echo "publish-images: TAGS is empty" >&2; exit 2; }

subjects=()
while IFS= read -r ref; do
  [[ -z "${ref}" ]] && continue
  base="${ref%:*}"
  image="${base##*/}"
  for registry in ${TARGET_REGISTRIES}; do
    name="${registry}/${image}"
    for tag in ${TAGS}; do
      docker tag "${ref}" "${name}:${tag}"
      docker push --quiet "${name}:${tag}" >&2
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
