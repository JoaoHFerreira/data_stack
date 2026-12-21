#!/usr/bin/env bash
# Install the pinned binary linters of ci/ into ci/.bin (gitignored): actionlint, the
# ShellCheck binary and (optional) act. Every archive is checked against a pinned SHA-256.
#   ci/scripts/install-tools.sh                 # actionlint shellcheck
#   ci/scripts/install-tools.sh act             # also act, to run workflows locally
# yamllint, zizmor and ruff come from PyPI through uv (ci/pyproject.toml, uv.lock).
set -euo pipefail

ACTIONLINT_VERSION=1.7.12
SHELLCHECK_VERSION=0.12.0
ACT_VERSION=0.2.99
BIN_DIR="${BIN_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.bin}"

os="$(uname -s | tr '[:upper:]' '[:lower:]')"
case "$(uname -m)" in
  x86_64 | amd64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *) echo "unsupported architecture $(uname -m)" >&2; exit 1 ;;
esac

sha() {
  case "$1/${os}/${arch}" in
    actionlint/linux/amd64) echo 8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 ;;
    actionlint/linux/arm64) echo 325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6 ;;
    actionlint/darwin/amd64) echo 5b44c3bc2255115c9b69e30efc0fecdf498fdb63c5d58e17084fd5f16324c644 ;;
    actionlint/darwin/arm64) echo aba9ced2dee8d27fecca3dc7feb1a7f9a52caefa1eb46f3271ea66b6e0e6953f ;;
    shellcheck/linux/amd64) echo 28827970d4166f58329182a0593f506ea54b40e34f18414ff43392baff9dc754 ;;
    shellcheck/linux/arm64) echo ce1d8583a588c1065afc6808ee2d80746d463228323281e625300b3c5df35491 ;;
    shellcheck/darwin/amd64) echo 31b90f7479ff233e612e5a30b8120bd16194bc7453e9dfdbec40328ad791850a ;;
    shellcheck/darwin/arm64) echo 4ea9ce683eb2a3350fb87940161b0c2c15e5d98dff3f410860401c9c9664c11a ;;
    act/linux/amd64) echo 244abf6b011257ae959be907d618a8243863991020190c9107e151b545e32cdd ;;
    act/linux/arm64) echo e7544abd0d74a06fd63a158a45c0f935c54a3f8759bf4c615034b1eb66d3a950 ;;
    act/darwin/amd64) echo 67129cc527906cad2cbfe90fbae73d0fc9c077d481c8fea2da874c94e0500203 ;;
    act/darwin/arm64) echo 53e650238211e6af86458c252e896dac30497eb16fecf08dd7fef4d9ce6eec5b ;;
  esac
}

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT
mkdir -p "${BIN_DIR}"

fetch() { # fetch <tool> <url> <file>
  curl -fsSL --retry 3 -o "${tmp}/$3" "$2"
  echo "$(sha "$1")  ${tmp}/$3" | sha256sum -c --quiet - || { echo "checksum mismatch: $3" >&2; exit 1; }
}

for tool in "${@:-actionlint shellcheck}"; do
  for t in ${tool}; do
    case "${t}" in
      actionlint)
        grep -qx "${ACTIONLINT_VERSION}" <<<"$("${BIN_DIR}/actionlint" -version 2>/dev/null)" && continue
        f="actionlint_${ACTIONLINT_VERSION}_${os}_${arch}.tar.gz"
        fetch actionlint "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/${f}" "${f}"
        tar -xzf "${tmp}/${f}" -C "${tmp}" actionlint && install -m 0755 "${tmp}/actionlint" "${BIN_DIR}/" ;;
      shellcheck)
        grep -q "version: ${SHELLCHECK_VERSION}" <<<"$("${BIN_DIR}/shellcheck" --version 2>/dev/null)" && continue
        a="$([[ ${arch} == arm64 ]] && echo aarch64 || echo x86_64)"
        f="shellcheck-v${SHELLCHECK_VERSION}.${os}.${a}.tar.xz"
        fetch shellcheck "https://github.com/koalaman/shellcheck/releases/download/v${SHELLCHECK_VERSION}/${f}" "${f}"
        tar -xJf "${tmp}/${f}" -C "${tmp}" && install -m 0755 "${tmp}/shellcheck-v${SHELLCHECK_VERSION}/shellcheck" "${BIN_DIR}/" ;;
      act)
        grep -q "${ACT_VERSION}" <<<"$("${BIN_DIR}/act" --version 2>/dev/null)" && continue
        o="$([[ ${os} == darwin ]] && echo Darwin || echo Linux)"
        a="$([[ ${arch} == arm64 ]] && echo arm64 || echo x86_64)"
        f="act_${o}_${a}.tar.gz"
        fetch act "https://github.com/nektos/act/releases/download/v${ACT_VERSION}/${f}" "${f}"
        tar -xzf "${tmp}/${f}" -C "${tmp}" act && install -m 0755 "${tmp}/act" "${BIN_DIR}/" ;;
      *) echo "unknown tool ${t} (actionlint shellcheck act)" >&2; exit 2 ;;
    esac
    echo "install-tools: ${t} -> ${BIN_DIR}" >&2
  done
done
