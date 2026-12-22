#!/usr/bin/env bash
# Copy images (by digest, without rebuilding) from GHCR into an environment's registry, so
# that every image exists there under $IMAGE_TAG: the one tag of the charts and the pipelines.
#
#   python3 ci/scripts/image_list.py | ci/scripts/promote-images.sh
#
# For each image name on stdin: if $TARGET_REGISTRY/<image>:$IMAGE_TAG exists, skip
# (ECR tags are immutable); else copy $SOURCE_REGISTRY/<image>:$IMAGE_TAG, falling back to
# :$SOURCE_TAG (main) for images not rebuilt at that commit. An image that exists in neither
# stops the deployment before anything is copied: its pods could not start. CD publishes every
# image before it deploys, so no case needs to continue without one.
set -euo pipefail
: "${SOURCE_REGISTRY:?}" "${TARGET_REGISTRY:?}" "${IMAGE_TAG:?is empty: a deployment needs the tag of the images to run}"
SOURCE_TAG="${SOURCE_TAG:-main}"
SOURCE_REGISTRY="$(echo "${SOURCE_REGISTRY}" | tr "[:upper:]" "[:lower:]")"  # GHCR names are lowercase

source_tags=("${IMAGE_TAG}")
[[ "${SOURCE_TAG}" == "${IMAGE_TAG}" ]] || source_tags+=("${SOURCE_TAG}")

inspect_error=""  # why the last image was not found: absent, or no access
exists() { inspect_error="$(docker buildx imagetools inspect "$1" 2>&1 >/dev/null)"; }

find_source() {  # find_source IMAGE: sets $source, or fails
  local tag
  for tag in "${source_tags[@]}"; do
    source="${SOURCE_REGISTRY}/$1:${tag}"
    if exists "${source}"; then return 0; fi
  done
  return 1
}

sources=()
targets=()
read_images=0
missing=0
while IFS= read -r image; do
  [[ -z "${image}" ]] && continue
  read_images=$((read_images + 1))
  target="${TARGET_REGISTRY}/${image}:${IMAGE_TAG}"
  if exists "${target}"; then
    echo "promote: ${target} already present"
  elif find_source "${image}"; then
    sources+=("${source}")
    targets+=("${target}")
  else
    echo "::error title=image not published::${image}: ${SOURCE_REGISTRY} has no tag ${source_tags[*]} (${inspect_error##*$'\n'})"
    missing=$((missing + 1))
  fi
done

# A pipe hides the failure of the command that writes the names.
((read_images > 0)) || { echo "promote: no image names on stdin" >&2; exit 1; }
if ((missing > 0)); then
  echo "promote: ${missing} image(s) missing, nothing copied or deployed. Run the CD workflow to publish them," \
    "or deploy a commit that was deployed to this environment before." >&2
  exit 1
fi

for ((i = 0; i < ${#targets[@]}; i++)); do
  docker buildx imagetools create --tag "${targets[i]}" "${sources[i]}" || {
    echo "::error title=image not copied::${targets[i]}: if its ECR repository does not exist yet, create it first (ci/README.md, First deployment and new images)"
    exit 1
  }
  echo "promote: ${sources[i]} -> ${targets[i]}"
done
