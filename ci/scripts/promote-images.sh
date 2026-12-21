#!/usr/bin/env bash
# Copy images (by digest, without rebuilding) from GHCR into an environment's registry, so
# that every image exists there under $IMAGE_TAG (the tag the deployment pins).
#
#   python3 ci/scripts/image_list.py | ci/scripts/promote-images.sh
#
# For each image name on stdin: if $TARGET_REGISTRY/<image>:$IMAGE_TAG exists, skip
# (ECR tags are immutable); else copy $SOURCE_REGISTRY/<image>:$IMAGE_TAG, falling back to
# :$SOURCE_TAG (main or latest) for images not rebuilt at that commit. Images that exist in
# neither are reported and skipped (never released yet).
set -euo pipefail
: "${SOURCE_REGISTRY:?}" "${TARGET_REGISTRY:?}" "${IMAGE_TAG:?}"
SOURCE_TAG="${SOURCE_TAG:-main}"
SOURCE_REGISTRY="$(echo "${SOURCE_REGISTRY}" | tr "[:upper:]" "[:lower:]")"  # GHCR names are lowercase

exists() { docker buildx imagetools inspect "$1" >/dev/null 2>&1; }

while IFS= read -r image; do
  [[ -z "${image}" ]] && continue
  target="${TARGET_REGISTRY}/${image}:${IMAGE_TAG}"
  if exists "${target}"; then
    echo "promote: ${target} already present"
    continue
  fi
  source=""
  for tag in "${IMAGE_TAG}" "${SOURCE_TAG}"; do
    if exists "${SOURCE_REGISTRY}/${image}:${tag}"; then
      source="${SOURCE_REGISTRY}/${image}:${tag}"
      break
    fi
  done
  if [[ -z "${source}" ]]; then
    echo "::warning title=promote::${image}: no ${IMAGE_TAG} or ${SOURCE_TAG} tag in ${SOURCE_REGISTRY}; skipped"
    continue
  fi
  docker buildx imagetools create --tag "${target}" "${source}"
  echo "promote: ${source} -> ${target}"
done
