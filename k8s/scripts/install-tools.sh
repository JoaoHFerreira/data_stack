#!/usr/bin/env bash
# Install the pinned tools of k8s/ into a local bin dir (default k8s/.bin, gitignored):
# helm, the helm-unittest plugin, kubeconform, promtool, kind and kubectl. Idempotent: a tool whose
# pinned version is already installed is skipped. Every download is checked against the
# checksum the project publishes.
#
#   k8s/scripts/install-tools.sh               # all tools
#   k8s/scripts/install-tools.sh helm kubeconform
#   BIN_DIR=/opt/tools k8s/scripts/install-tools.sh
#
# Sources (all official): helm from get.helm.sh, or, where that host is not reachable,
# built from the official module with `go install` (verified by sum.golang.org);
# helm-unittest, kubeconform, promtool and kind from GitHub releases; kubectl from dl.k8s.io.
set -euo pipefail

HELM_VERSION="${HELM_VERSION:-v3.22.2}"
HELM_UNITTEST_VERSION="${HELM_UNITTEST_VERSION:-1.1.0}"
HELM_UNITTEST_SHA256="${HELM_UNITTEST_SHA256:-3a8adc16a6d56cb2176b3668b4c4a3ec55130a8a8a52ae78804fd9b12ddf3418}"
KUBECONFORM_VERSION="${KUBECONFORM_VERSION:-v0.7.0}"
KUBECONFORM_SHA256="${KUBECONFORM_SHA256:-c31518ddd122663b3f3aa874cfe8178cb0988de944f29c74a0b9260920d115d3}"
PROMTOOL_VERSION="${PROMTOOL_VERSION:-3.17.0}"     # the Prometheus of charts/observability
PROMTOOL_SHA256="${PROMTOOL_SHA256:-9a73a05033c76ccec9dba2285eabdd897d347186908fa79417356f915fdb9427}"
KIND_VERSION="${KIND_VERSION:-v0.30.0}"
KIND_SHA256="${KIND_SHA256:-517ab7fc89ddeed5fa65abf71530d90648d9638ef0c4cde22c2c11f8097b8889}"
KUBECTL_VERSION="${KUBECTL_VERSION:-v1.34.1}"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${BIN_DIR:-$HERE/.bin}"
HELM_PLUGINS="${HELM_PLUGINS:-$BIN_DIR/helm-plugins}"
OS="$(uname -s | tr '[:upper:]' '[:lower:]')"
case "$(uname -m)" in
  x86_64 | amd64) ARCH=amd64 ;;
  aarch64 | arm64) ARCH=arm64 ;;
  *) echo "unsupported architecture $(uname -m)" >&2; exit 1 ;;
esac
# The pinned checksums above are for linux/amd64; other platforms verify against the
# checksum files the projects publish next to the binaries.
PINNED=$([[ "$OS/$ARCH" == linux/amd64 ]] && echo 1 || echo 0)

mkdir -p "$BIN_DIR" "$HELM_PLUGINS"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

log() { printf '\033[1m[install-tools]\033[0m %s\n' "$*" >&2; }
fetch() { curl -fsSL --retry 3 --retry-delay 2 -o "$2" "$1"; }
verify() { # verify <file> <sha256>
  echo "$2  $1" | sha256sum -c --quiet - || { echo "checksum mismatch for $1" >&2; exit 1; }
}

install_helm() {
  if [[ -x "$BIN_DIR/helm" ]] && "$BIN_DIR/helm" version --template '{{.Version}}' 2>/dev/null | grep -qx "$HELM_VERSION"; then
    log "helm $HELM_VERSION already installed"; return
  fi
  local tarball="helm-$HELM_VERSION-$OS-$ARCH.tar.gz"
  if fetch "https://get.helm.sh/$tarball" "$TMP/$tarball" 2>/dev/null \
     && fetch "https://get.helm.sh/$tarball.sha256sum" "$TMP/helm.sha256" 2>/dev/null; then
    verify "$TMP/$tarball" "$(awk '{print $1}' "$TMP/helm.sha256")"
    tar -xzf "$TMP/$tarball" -C "$TMP"
    install -m 0755 "$TMP/$OS-$ARCH/helm" "$BIN_DIR/helm"
  elif command -v go >/dev/null; then
    log "get.helm.sh not reachable: building helm $HELM_VERSION from the official Go module"
    GOBIN="$BIN_DIR" CGO_ENABLED=0 GOFLAGS=-mod=mod \
      go install -ldflags "-s -w -X helm.sh/helm/v3/internal/version.version=$HELM_VERSION" \
      "helm.sh/helm/v3/cmd/helm@$HELM_VERSION"
  else
    echo "cannot download helm (get.helm.sh unreachable) and Go is not installed" >&2; exit 1
  fi
  log "helm $("$BIN_DIR/helm" version --short)"
}

install_helm_unittest() {
  local dir="$HELM_PLUGINS/helm-unittest"
  if [[ -f "$dir/plugin.yaml" ]] && grep -q "version: \"\?$HELM_UNITTEST_VERSION\"\?" "$dir/plugin.yaml"; then
    log "helm-unittest $HELM_UNITTEST_VERSION already installed"; return
  fi
  local tgz="helm-unittest-$OS-$ARCH-$HELM_UNITTEST_VERSION.tgz"
  local base="https://github.com/helm-unittest/helm-unittest/releases/download/v$HELM_UNITTEST_VERSION"
  fetch "$base/$tgz" "$TMP/$tgz"
  if [[ $PINNED == 1 ]]; then verify "$TMP/$tgz" "$HELM_UNITTEST_SHA256"; else
    fetch "$base/helm-unittest-checksum.sha" "$TMP/hu.sha"
    verify "$TMP/$tgz" "$(grep "$tgz" "$TMP/hu.sha" | awk '{print $1}')"
  fi
  # plugin.yaml runs $HELM_PLUGIN_DIR/untt-<os>-<arch> (untt-macos-* on darwin)
  rm -rf "$dir" && mkdir -p "$dir"
  tar -xzf "$TMP/$tgz" -C "$dir"
  chmod 0755 "$dir"/untt-*
  log "helm-unittest $HELM_UNITTEST_VERSION -> $dir"
}

install_kubeconform() {
  if [[ -x "$BIN_DIR/kubeconform" ]] && "$BIN_DIR/kubeconform" -v 2>/dev/null | grep -qx "$KUBECONFORM_VERSION"; then
    log "kubeconform $KUBECONFORM_VERSION already installed"; return
  fi
  local tgz="kubeconform-$OS-$ARCH.tar.gz"
  local base="https://github.com/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION"
  fetch "$base/$tgz" "$TMP/$tgz"
  if [[ $PINNED == 1 ]]; then verify "$TMP/$tgz" "$KUBECONFORM_SHA256"; else
    fetch "$base/CHECKSUMS" "$TMP/kc.sha"
    verify "$TMP/$tgz" "$(grep " $tgz\$" "$TMP/kc.sha" | awk '{print $1}')"
  fi
  tar -xzf "$TMP/$tgz" -C "$TMP" kubeconform
  install -m 0755 "$TMP/kubeconform" "$BIN_DIR/kubeconform"
  log "kubeconform $KUBECONFORM_VERSION"
}

install_promtool() {
  if [[ -x "$BIN_DIR/promtool" ]] && "$BIN_DIR/promtool" --version 2>&1 | grep -q "version $PROMTOOL_VERSION "; then
    log "promtool $PROMTOOL_VERSION already installed"; return
  fi
  local name="prometheus-$PROMTOOL_VERSION.$OS-$ARCH"
  local base="https://github.com/prometheus/prometheus/releases/download/v$PROMTOOL_VERSION"
  fetch "$base/$name.tar.gz" "$TMP/$name.tar.gz"
  if [[ $PINNED == 1 ]]; then verify "$TMP/$name.tar.gz" "$PROMTOOL_SHA256"; else
    fetch "$base/sha256sums.txt" "$TMP/prometheus.sha"
    verify "$TMP/$name.tar.gz" "$(grep " $name.tar.gz\$" "$TMP/prometheus.sha" | awk '{print $1}')"
  fi
  tar -xzf "$TMP/$name.tar.gz" -C "$TMP" "$name/promtool"
  install -m 0755 "$TMP/$name/promtool" "$BIN_DIR/promtool"
  log "promtool $PROMTOOL_VERSION"
}

install_kind() {
  if [[ -x "$BIN_DIR/kind" ]] && "$BIN_DIR/kind" version 2>/dev/null | grep -q "kind $KIND_VERSION "; then
    log "kind $KIND_VERSION already installed"; return
  fi
  local base="https://github.com/kubernetes-sigs/kind/releases/download/$KIND_VERSION"
  fetch "$base/kind-$OS-$ARCH" "$TMP/kind"
  if [[ $PINNED == 1 ]]; then verify "$TMP/kind" "$KIND_SHA256"; else
    fetch "$base/kind-$OS-$ARCH.sha256sum" "$TMP/kind.sha"
    verify "$TMP/kind" "$(awk '{print $1}' "$TMP/kind.sha")"
  fi
  install -m 0755 "$TMP/kind" "$BIN_DIR/kind"
  log "kind $KIND_VERSION"
}

install_kubectl() {
  if [[ -x "$BIN_DIR/kubectl" ]] && "$BIN_DIR/kubectl" version --client 2>/dev/null | grep -q "Client Version: $KUBECTL_VERSION\$"; then
    log "kubectl $KUBECTL_VERSION already installed"; return
  fi
  local base="https://dl.k8s.io/release/$KUBECTL_VERSION/bin/$OS/$ARCH"
  fetch "$base/kubectl" "$TMP/kubectl"
  fetch "$base/kubectl.sha256" "$TMP/kubectl.sha256"
  verify "$TMP/kubectl" "$(cat "$TMP/kubectl.sha256")"
  install -m 0755 "$TMP/kubectl" "$BIN_DIR/kubectl"
  log "kubectl $KUBECTL_VERSION"
}

tools=("$@")
[[ ${#tools[@]} -eq 0 ]] && tools=(helm helm-unittest kubeconform promtool kind kubectl)
for tool in "${tools[@]}"; do
  case "$tool" in
    helm) install_helm ;;
    helm-unittest) install_helm_unittest ;;
    kubeconform) install_kubeconform ;;
    promtool) install_promtool ;;
    kind) install_kind ;;
    kubectl) install_kubectl ;;
    *) echo "unknown tool: $tool (helm helm-unittest kubeconform promtool kind kubectl)" >&2; exit 2 ;;
  esac
done
log "tools in $BIN_DIR (plugins in $HELM_PLUGINS)"
