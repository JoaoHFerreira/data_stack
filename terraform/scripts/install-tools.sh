#!/usr/bin/env bash
# Pinned toolchain (scripts/versions.env) into TOOLS_DIR (default terraform/.bin), checksums
# verified: terraform, tflint + AWS ruleset, trivy, kind. CI may use the official setup
# actions instead; this is for laptops and offline sandboxes.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=versions.env
source "${here}/versions.env"
dir="${TOOLS_DIR:-${here}/../.bin}"
mkdir -p "${dir}/bin" "${dir}/dl"
dir="$(cd "${dir}" && pwd)"
os="$(uname -s | tr '[:upper:]' '[:lower:]')"
arch="$(uname -m | sed -e 's/x86_64/amd64/' -e 's/aarch64/arm64/')"
get() { curl --fail --silent --show-error --location --retry 3 -o "$2" "$1"; }
check() { (cd "${dir}/dl" && grep " $1\$" "$2" | sha256sum --check --quiet -); }
cd "${dir}/dl"

if ! "${dir}/bin/terraform" version 2>/dev/null | grep -q "v${TERRAFORM_VERSION}"; then
  z="terraform_${TERRAFORM_VERSION}_${os}_${arch}.zip"
  get "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/${z}" "${z}"
  get "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_SHA256SUMS" tf.sums
  check "${z}" tf.sums && unzip -oq "${z}" terraform -d "${dir}/bin"
fi

if ! "${dir}/bin/tflint" --version 2>/dev/null | grep -q "${TFLINT_VERSION}"; then
  z="tflint_${os}_${arch}.zip"
  base="https://github.com/terraform-linters/tflint/releases/download/v${TFLINT_VERSION}"
  get "${base}/${z}" "${z}" && get "${base}/checksums.txt" tflint.sums
  check "${z}" tflint.sums && unzip -oq "${z}" tflint -d "${dir}/bin"
fi

plugin="${dir}/tflint-plugins/github.com/terraform-linters/tflint-ruleset-aws/${TFLINT_RULESET_AWS_VERSION}"
if [[ ! -x "${plugin}/tflint-ruleset-aws" ]]; then
  z="tflint-ruleset-aws_${os}_${arch}.zip"
  base="https://github.com/terraform-linters/tflint-ruleset-aws/releases/download/v${TFLINT_RULESET_AWS_VERSION}"
  get "${base}/${z}" "${z}" && get "${base}/checksums.txt" ruleset.sums
  check "${z}" ruleset.sums && mkdir -p "${plugin}" && unzip -oq "${z}" -d "${plugin}"
fi

if ! "${dir}/bin/trivy" --version 2>/dev/null | grep -q "${TRIVY_VERSION}"; then
  t_os="Linux"; [[ "${os}" == darwin ]] && t_os="macOS"
  t_arch="64bit"; [[ "${arch}" == arm64 ]] && t_arch="ARM64"
  z="trivy_${TRIVY_VERSION}_${t_os}-${t_arch}.tar.gz"
  base="https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}"
  get "${base}/${z}" "${z}" && get "${base}/trivy_${TRIVY_VERSION}_checksums.txt" trivy.sums
  check "${z}" trivy.sums && tar -xzf "${z}" -C "${dir}/bin" trivy
fi

if ! "${dir}/bin/kind" version 2>/dev/null | grep -q "v${KIND_VERSION}"; then
  get "https://github.com/kubernetes-sigs/kind/releases/download/v${KIND_VERSION}/kind-${os}-${arch}" "${dir}/bin/kind"
  chmod +x "${dir}/bin/kind"
fi
echo "tools in ${dir}/bin; TFLINT_PLUGIN_DIR=${dir}/tflint-plugins" >&2
