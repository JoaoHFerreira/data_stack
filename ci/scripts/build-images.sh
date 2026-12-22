#!/usr/bin/env bash
# Build a component's images through the contract (`make -C <path> image`) and list them.
#
# Usage: ci/scripts/build-images.sh <component-path> [EXPECTED_IMAGE...]
#
# Builds with IMAGE_REGISTRY=$BUILD_REGISTRY (default ci.local/data-stack) and a unique
# IMAGE_TAG=$BUILD_TAG (default build-<run id>-<attempt>), then discovers the images that
# tag produced, so CI never hard-codes how many images a Makefile builds.
# Prints one local reference per line; with $GITHUB_OUTPUT set, also writes
#   refs=<multi-line list>   names=<JSON list of image names>
#   registry=<IMAGE_REGISTRY>   tag=<IMAGE_TAG>   (for `make test-image` of the same images)
# Fails when an expected image (ci/components.toml `images`) was not built.
# DOCKER_BUILD_ARGS is passed through (CI: --load + GHA cache).
set -euo pipefail

[[ $# -ge 1 ]] || { echo "usage: $0 <component-path> [EXPECTED_IMAGE...]" >&2; exit 2; }
path="$1"
shift
registry="${BUILD_REGISTRY:-ci.local/data-stack}"
tag="${BUILD_TAG:-build-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}}"

make -C "${path}" image IMAGE_REGISTRY="${registry}" IMAGE_TAG="${tag}" \
  DOCKER_BUILD_ARGS="${DOCKER_BUILD_ARGS:-}" >&2

refs="$(docker image ls --filter "reference=${registry}/*:${tag}" --format '{{.Repository}}:{{.Tag}}' | sort -u)"
names=()
while IFS= read -r ref; do
  [[ -z "${ref}" ]] && continue
  name="${ref#"${registry}/"}"
  names+=("${name%:*}")
done <<<"${refs}"

status=0
for expected in "$@"; do
  found=0
  for name in ${names[@]+"${names[@]}"}; do [[ "${name}" == "${expected}" ]] && found=1; done
  if [[ ${found} -eq 0 ]]; then
    echo "::error title=image not built::${path}: 'make image' did not build ${expected} (declared in ci/components.toml)" >&2
    status=1
  fi
done
for name in ${names[@]+"${names[@]}"}; do
  declared=0
  for expected in "$@"; do [[ "${name}" == "${expected}" ]] && declared=1; done
  [[ ${declared} -eq 1 ]] || echo "::warning title=undeclared image::${path} built ${name}: add it to ci/components.toml images" >&2
done
[[ ${status} -eq 0 ]] || exit "${status}"
[[ -n "${refs}" ]] || echo "build-images: no images built for ${path}" >&2

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  json="$(printf '%s\n' ${names[@]+"${names[@]}"} | python3 -c 'import json,sys; print(json.dumps([l for l in sys.stdin.read().split() if l]))')"
  {
    echo "refs<<__REFS__"
    echo "${refs}"
    echo "__REFS__"
    echo "names=${json}"
    echo "registry=${registry}"
    echo "tag=${tag}"
  } >>"${GITHUB_OUTPUT}"
fi
echo "${refs}"
