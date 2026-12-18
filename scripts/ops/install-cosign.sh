#!/bin/bash
# Install the cosign release pinned in scripts/lib/cosign.pin, verifying its SHA-256.
#
# Usage: scripts/ops/install-cosign.sh [--dest DIR]     (default DIR: ~/.local/bin)
#
# The binary is downloaded from the sigstore/cosign GitHub release, compared with the checksum
# committed in scripts/lib/cosign.pin, and installed only when they match; on a mismatch the
# download is deleted and the script exits 1. OT_COSIGN_BASE_URL overrides the download
# location (tests serve a file:// directory).
#
# Exit: 0 installed · 1 download or checksum failure · 2 misuse / unsupported platform

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIN_FILE="${OT_COSIGN_PIN_FILE:-$SCRIPT_DIR/../lib/cosign.pin}"
DEST="${HOME}/.local/bin"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dest)
            DEST="${2:?--dest needs a directory}"; shift 2
            ;;
        -h | --help)
            sed -n '2,12p' "$0" | sed 's/^# \?//'; exit 0
            ;;
        *)
            echo "unknown argument: $1" >&2; exit 2
            ;;
    esac
done

pin() { sed -n "s/^$1=//p" "$PIN_FILE" | head -n 1; }

version="$(pin version)"
[[ -n "$version" ]] || {
    echo "no version in $PIN_FILE" >&2; exit 2
}

case "$(uname -s)" in Linux) os=linux ;; Darwin) os=darwin ;; *)
    echo "unsupported OS: $(uname -s)" >&2; exit 2
    ;;
esac
case "$(uname -m)" in x86_64 | amd64) arch=amd64 ;; aarch64 | arm64) arch=arm64 ;; *)
    echo "unsupported arch: $(uname -m)" >&2; exit 2
    ;;
esac

expected="$(pin "sha256_${os}_${arch}")"
[[ -n "$expected" ]] || {
    echo "no sha256_${os}_${arch} in $PIN_FILE" >&2; exit 2
}

base="${OT_COSIGN_BASE_URL:-https://github.com/sigstore/cosign/releases/download/${version}}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "downloading cosign ${version} (${os}/${arch})" >&2
curl -sSfL --retry 3 --max-time 300 -o "$tmp/cosign" "${base}/cosign-${os}-${arch}" ||
    {
        echo "download failed: ${base}/cosign-${os}-${arch}" >&2; exit 1
    }

actual="$(sha256sum "$tmp/cosign" 2>/dev/null || shasum -a 256 "$tmp/cosign")"
actual="${actual%% *}"
if [[ "$actual" != "$expected" ]]; then
    echo "checksum mismatch for cosign ${version} ${os}/${arch}: expected ${expected}, got ${actual}" >&2
    echo "refusing to install" >&2
    exit 1
fi

mkdir -p "$DEST"
install -m 0755 "$tmp/cosign" "$DEST/cosign"
echo "installed $DEST/cosign (${version}, sha256 verified)" >&2
