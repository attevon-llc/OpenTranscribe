#!/bin/bash
# Release-side signing helpers, sourced by sign-artifacts.sh and signing-keys.sh. The verifier these
# must satisfy is scripts/lib/release-verify.sh; the design is docs/design/update_signing_plan.md.
#
# Callers set REPO_ROOT. The private key is the ONE cosign key of the image signing
# (COSIGN_KEY + COSIGN_PASSWORD, scripts/lib/image-signing.sh); every cosign call goes through that
# library, so it is always the pinned cosign. Nothing here reads key material: cosign gets a path.

SIGNING_VERIFY_LIB="${REPO_ROOT:?signing-lib.sh needs REPO_ROOT}/scripts/lib/release-verify.sh"
# shellcheck source=scripts/lib/release-verify.sh
source "$SIGNING_VERIFY_LIB"
# shellcheck source=scripts/lib/image-signing.sh
source "$REPO_ROOT/scripts/lib/image-signing.sh"

# SHA-256 (hex) of the DER SubjectPublicKeyInfo of public key file $1: the fingerprint of a key.
signing_fingerprint() {
    openssl pkey -pubin -in "$1" -outform DER 2>/dev/null | openssl dgst -sha256 | awk '{print $NF}'
}

# Fingerprints of the embedded keyring, one per line (empty when no key is embedded).
signing_keyring_fingerprints() {
    local dir key
    dir="$(mktemp -d "${TMPDIR:-/tmp}/ot-signing-keys.XXXXXX")" || return 1
    release_signing_split_keyring "$dir" >/dev/null
    for key in "$dir"/key*.pem; do
        [[ -f "$key" ]] && signing_fingerprint "$key"
    done
    rm -rf "$dir"
    return 0
}

# True when public key file $1 is an ECDSA P-256 key.
signing_is_p256_public() {
    openssl pkey -pubin -in "$1" -text -noout 2>/dev/null | grep -qiE 'prime256v1|P-256'
}

# Print the manifest paths (one per line) that release-manifest.txt at git ref $1 lists.
signing_manifest_paths() {
    git -C "$REPO_ROOT" show "$1:release-manifest.txt" | while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in '' | '#'*) continue ;; esac
        printf '%s' "$line" | cut -f1 | tr -d '[:space:]'
        printf '\n'
    done
}

# Write the signed-sums document for tag $1 to $2: header, then "<sha256>  <path>" for
# release-manifest.txt and every manifest path that exists as a blob at the tag. Hashes come from
# `git show`, the committed bytes, never the working tree. A manifest path that is missing at the
# tag is only acceptable when the manifest marks it optional (same rule the installer applies).
signing_build_sums() {
    local tag="$1" out="$2" path line digest
    git -C "$REPO_ROOT" rev-parse --verify --quiet "$tag^{commit}" >/dev/null || {
        echo "tag '$tag' does not resolve to a commit" >&2
        return 1
    }
    {
        printf '# opentranscribe-release-sums v1 %s\n' "$tag"
        {
            printf 'release-manifest.txt\n'
            signing_manifest_paths "$tag"
        } | sort -u | while IFS= read -r path; do
            [[ -n "$path" ]] || continue
            if [[ "$(git -C "$REPO_ROOT" cat-file -t "$tag:$path" 2>/dev/null)" == blob ]]; then
                digest="$(git -C "$REPO_ROOT" show "$tag:$path" | openssl dgst -sha256 | awk '{print $NF}')"
                printf '%s  %s\n' "$digest" "$path"
            else
                line="$(git -C "$REPO_ROOT" show "$tag:release-manifest.txt" | awk -F'\t' -v p="$path" '{gsub(/[ \t]+$/, "", $1)} $1 == p {print $2; exit}')"
                case ",$line," in
                    *,optional,*) ;;
                    *)
                        echo "required manifest path missing at $tag: $path" >&2
                        printf 'MISSING %s\n' "$path"
                        ;;
                esac
            fi
        done
    } >"$out"
    if grep -q '^MISSING ' "$out"; then
        rm -f "$out"
        return 1
    fi
    return 0
}

# Validate COSIGN_KEY for signing the release file list; message and return 1 if unusable. The key
# checks (mode, outside the checkout, password, a key of security/keys/) are the image-signing ones,
# so the two signing paths cannot disagree; on top of them the key must be in the keyring EMBEDDED in
# the installer, which is what users verify against.
signing_check_private_key() {
    local pub fp
    IMGSIGN_DRY_RUN=false
    if ! imgsign_preflight; then
        printf '%s\n' "${IMGSIGN_PROBLEMS[@]}" >&2
        return 1
    fi
    pub="$(mktemp "${TMPDIR:-/tmp}/ot-signing-pub.XXXXXX")" || return 1
    cosign public-key --key "$COSIGN_KEY" >"$pub" 2>/dev/null
    if ! signing_is_p256_public "$pub"; then
        rm -f "$pub"
        echo "signing key $COSIGN_KEY is not an ECDSA P-256 key" >&2
        return 1
    fi
    fp="$(signing_fingerprint "$pub")"
    rm -f "$pub"
    if ! signing_keyring_fingerprints | grep -qx "$fp"; then
        echo "signing key $COSIGN_KEY (fingerprint $fp) is not in the embedded keyring (run signing-keys.sh sync)" >&2
        return 1
    fi
    return 0
}

# Sign file $1 with COSIGN_KEY into $2 as a DER ECDSA signature over SHA-256, the form
# `openssl dgst -sha256 -verify` checks. cosign signs with its default signing config, so the same
# signature is also uploaded to the public Rekor log; the bundle it writes holds the raw signature.
signing_sign() {
    local file="$1" out="$2" dir rc=0
    command -v jq >/dev/null 2>&1 || {
        echo "jq is required to read the cosign bundle" >&2; return 1
    }
    dir="$(mktemp -d "${TMPDIR:-/tmp}/ot-cosign-bundle.XXXXXX")" || return 1
    if imgsign_sign_blob "$file" "$dir/bundle.json" >/dev/null; then
        jq -er '.messageSignature.signature' "$dir/bundle.json" | base64 -d >"$out" || rc=1
    else
        rc=1
    fi
    rm -rf "$dir"
    return "$rc"
}
