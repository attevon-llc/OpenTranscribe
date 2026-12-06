#!/bin/bash
# Sign the release file list for a tag: writes release-artifacts.sums and its signature(s), the assets
# the installer and `update-full` verify (docs/design/update_signing_plan.md). Called by 95-finish.sh.
#
# Usage: sign-artifacts.sh <version> [--dry-run] [--out DIR]
#
# Key supply (never in the repo, never on argv): COSIGN_KEY (path to the encrypted cosign private key)
# and COSIGN_PASSWORD, the same pair that signs the container images. The key must be mode 0600 or
# tighter, outside the checkout, and its public half must be in security/keys/ and so in the keyring
# embedded in scripts/lib/release-verify.sh. During a key rotation sign with the key that the OLDER
# installs already trust; the next release is signed with the new one (releasing.md, "Rotating the key").
#
# --dry-run builds and prints the sums and checks the keyring, needs no key, signs nothing, writes
# nothing.
#
# cosign signs with its default signing config, so the signature is also recorded in the public Sigstore
# transparency log (Rekor); the installer still verifies the detached signature locally with openssl.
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
while (($# > 0)); do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --out)
            OUT="${2:?--out needs a directory}"; shift
            ;;
        -h | --help)
            usage; exit 0
            ;;
        -*)
            echo "unknown option: $1" >&2; exit 2
            ;;
        *) [[ -z "$VERSION" ]] && VERSION="$1" || {
            echo "unexpected argument: $1" >&2; exit 2
        } ;;
    esac
    shift
done
[[ -n "$VERSION" ]] || {
    usage; exit 2
}
OUT="${OUT:-$REPO_ROOT/.release/$VERSION/signing}"

command -v openssl >/dev/null 2>&1 || {
    echo "openssl is required" >&2; exit 3
}
if [[ -z "$(signing_keyring_fingerprints)" ]]; then
    echo "the embedded release keyring is empty: add the public key with scripts/release/signing-keys.sh add-public" >&2
    exit 3
fi

if [[ "$DRY_RUN" == true ]]; then
    sums="$(mktemp "${TMPDIR:-/tmp}/ot-sums.XXXXXX")"
    signing_build_sums "$VERSION" "$sums" || {
        rm -f "$sums"; exit 1
    }
    echo "dry-run: would sign $(grep -vc '^#' "$sums") file hashes for $VERSION; key not required, nothing written" >&2
    rm -f "$sums"
    exit 0
fi

signing_check_private_key || exit 3

mkdir -p "$OUT"
sums="$OUT/release-artifacts.sums"
signing_build_sums "$VERSION" "$sums" || exit 1
signing_sign "$sums" "$sums.sig" || {
    echo "signing the release file list failed" >&2; exit 1
}
produced=("$sums" "$sums.sig")

# Round trip through the shipped verifier: what the installer will do must accept what we produce.
rt="$(mktemp -d "${TMPDIR:-/tmp}/ot-signing-rt.XXXXXX")"
release_signing_split_keyring "$rt" >/dev/null
cp "$sums.sig" "$rt/sums.sig"
if ! release_signing_any_signature_valid "$rt" "$sums"; then
    rm -rf "$rt"
    echo "the produced signature does not verify against the embedded keyring" >&2
    exit 1
fi
rm -rf "$rt"

printf '%s\n' "${produced[@]}"
