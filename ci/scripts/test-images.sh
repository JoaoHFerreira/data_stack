#!/usr/bin/env bash
# Test the images that are about to be published: `make -C <path> test-image`, then check that each
# reference still is the image it was before, so that what is pushed is what was tested.
#
# Usage: ci/scripts/test-images.sh <component-path> <refs-file>
#   <refs-file>  local references from build-images.sh, one per line
# Environment:
#   IMAGE_REGISTRY, IMAGE_TAG  outputs `registry` and `tag` of build-images.sh
set -euo pipefail

[[ $# -eq 2 ]] || { echo "usage: $0 <component-path> <refs-file>" >&2; exit 2; }
path="$1"
refs="$2"
[[ -n "${IMAGE_REGISTRY:-}" ]] || { echo "test-images: IMAGE_REGISTRY is empty" >&2; exit 2; }
[[ -n "${IMAGE_TAG:-}" ]] || { echo "test-images: IMAGE_TAG is empty" >&2; exit 2; }

image_ids() {
  local ref id count=0
  while IFS= read -r ref; do
    [[ -z "${ref}" ]] && continue
    id="$(docker image inspect --format '{{.Id}}' "${ref}")" || return 1
    echo "${ref} ${id}"
    count=$((count + 1))
  done <"${refs}"
  ((count > 0)) || { echo "test-images: no image in ${refs}" >&2; return 1; }
}

built="$(image_ids)"
make -C "${path}" test-image IMAGE_REGISTRY="${IMAGE_REGISTRY}" IMAGE_TAG="${IMAGE_TAG}"
tested="$(image_ids)"
if [[ "${built}" != "${tested}" ]]; then
  echo "::error title=image changed::${path}: 'make test-image' replaced an image; nothing is published" >&2
  printf 'built:\n%s\nafter the tests:\n%s\n' "${built}" "${tested}" >&2
  exit 1
fi
