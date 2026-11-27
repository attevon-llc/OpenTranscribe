#!/bin/bash
# Sign the release file list for a tag: writes release-artifacts.sums and its signature(s), the assets
# the installer and `update-full` verify (docs/design/update_signing_plan.md). Called by 95-finish.sh.
#
# Usage: sign-artifacts.sh <version> [--dry-run] [--out DIR]
#
# Key supply (never in the repo, never on argv): RELEASE_SIGNING_KEY_FILE (PEM, ECDSA P-256) with an
# optional RELEASE_SIGNING_PASSPHRASE_FILE; RELEASE_SIGNING_KEY_FILE_2 / RELEASE_SIGNING_PASSPHRASE_FILE_2
# for the second key of a rotation window. The key must be mode 0600 or tighter, outside the checkout,
# and its public half must be in the keyring embedded in scripts/lib/release-verify.sh.
#
# --dry-run builds and prints the sums and checks the keyring, needs no key, signs nothing, writes
# nothing.
#
# Stdout: one produced file path per line. Exit: 0 signed (or dry-run ok) | 1 signing failed |
# 2 misuse | 3 precondition unmet (no key configured, or the key is unusable).

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
# shellcheck source=scripts/release/signing-lib.sh
source "$SCRIPT_DIR/signing-lib.sh"

usage() { sed -n '2,/^$/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; }

VERSION="" DRY_RUN=false OUT=""
while (( $# > 0 )); do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --out) OUT="${2:?--out needs a directory}"; shift ;;
        -h | --help) usage; exit 0 ;;
        -*) echo "unknown option: $1" >&2; exit 2 ;;
        *) [[ -z "$VERSION" ]] && VERSION="$1" || { echo "unexpected argument: $1" >&2; exit 2; } ;;
    esac
    shift
done
[[ -n "$VERSION" ]] || { usage; exit 2; }
OUT="${OUT:-$REPO_ROOT/.release/$VERSION/signing}"

command -v openssl >/dev/null 2>&1 || { echo "openssl is required" >&2; exit 3; }
if [[ -z "$(signing_keyring_fingerprints)" ]]; then
    echo "the embedded release keyring is empty: add the public key with scripts/release/signing-keys.sh add-public" >&2
    exit 3
fi

if [[ "$DRY_RUN" == true ]]; then
    sums="$(mktemp "${TMPDIR:-/tmp}/ot-sums.XXXXXX")"
    signing_build_sums "$VERSION" "$sums" || { rm -f "$sums"; exit 1; }
    echo "dry-run: would sign $(grep -vc '^#' "$sums") file hashes for $VERSION; key not required, nothing written" >&2
    rm -f "$sums"
    exit 0
fi

key1="${RELEASE_SIGNING_KEY_FILE:-}"
if [[ -z "$key1" ]]; then
    echo "RELEASE_SIGNING_KEY_FILE is not set: the release cannot be signed (see releasing.md, 'Signing key')" >&2
    exit 3
fi
signing_check_private_key "$key1" "${RELEASE_SIGNING_PASSPHRASE_FILE:-}" || exit 3
key2="${RELEASE_SIGNING_KEY_FILE_2:-}"
if [[ -n "$key2" ]]; then
    signing_check_private_key "$key2" "${RELEASE_SIGNING_PASSPHRASE_FILE_2:-}" || exit 3
fi

mkdir -p "$OUT"
sums="$OUT/release-artifacts.sums"
signing_build_sums "$VERSION" "$sums" || exit 1
signing_sign "$sums" "$key1" "${RELEASE_SIGNING_PASSPHRASE_FILE:-}" "$sums.sig" || { echo "signing with key 1 failed" >&2; exit 1; }
produced=("$sums" "$sums.sig")
if [[ -n "$key2" ]]; then
    signing_sign "$sums" "$key2" "${RELEASE_SIGNING_PASSPHRASE_FILE_2:-}" "$sums.sig2" || { echo "signing with key 2 failed" >&2; exit 1; }
    produced+=("$sums.sig2")
fi

# Round trip through the shipped verifier: what the installer will do must accept what we produce.
rt="$(mktemp -d "${TMPDIR:-/tmp}/ot-signing-rt.XXXXXX")"
release_signing_split_keyring "$rt" >/dev/null
cp "$sums.sig" "$rt/sums.sig"
[[ -f "$sums.sig2" ]] && cp "$sums.sig2" "$rt/sums.sig2"
if ! release_signing_any_signature_valid "$rt" "$sums"; then
    rm -rf "$rt"
    echo "the produced signature does not verify against the embedded keyring" >&2
    exit 1
fi
rm -rf "$rt"

printf '%s\n' "${produced[@]}"
