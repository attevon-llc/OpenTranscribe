#!/bin/bash
# Release-side signing helpers, sourced by sign-artifacts.sh and signing-keys.sh. The verifier these
# must satisfy is scripts/lib/release-verify.sh; the design is docs/design/update_signing_plan.md.
#
# Callers set REPO_ROOT. Nothing here reads a private key except release_signing_sign, and it only
# ever receives a file path (never key material on argv or in the environment).

SIGNING_VERIFY_LIB="${REPO_ROOT:?signing-lib.sh needs REPO_ROOT}/scripts/lib/release-verify.sh"
# shellcheck source=scripts/lib/release-verify.sh
source "$SIGNING_VERIFY_LIB"

# The main checkout's root (a worktree's keys must stay out of it too). Empty on failure, and callers
# treat empty as "unknown" by refusing: `"$empty"/*` would otherwise match every path.
signing_main_checkout() {
    (cd "$REPO_ROOT" && realpath "$(git rev-parse --git-common-dir)/..") 2>/dev/null
}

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
                    *) echo "required manifest path missing at $tag: $path" >&2; printf 'MISSING %s\n' "$path" ;;
                esac
            fi
        done
    } > "$out"
    if grep -q '^MISSING ' "$out"; then
        rm -f "$out"
        return 1
    fi
    return 0
}

# Validate private key file $1 (optional passphrase file $2) for signing; message + return 1 if unusable.
signing_check_private_key() {
    local key="$1" pass="${2:-}" mode real root common pub fp passin=()
    [[ -f "$key" ]] || { echo "signing key file not found: $key" >&2; return 1; }
    mode="$(stat -c %a "$key" 2>/dev/null)" || { echo "cannot stat $key" >&2; return 1; }
    if (( (8#$mode & 8#077) != 0 )); then
        echo "signing key $key is readable by group/others (mode $mode); chmod 600 it" >&2
        return 1
    fi
    real="$(realpath "$key")"
    root="$(realpath "$REPO_ROOT")"
    common="$(signing_main_checkout)"
    [[ -n "$common" ]] || { echo "cannot resolve the repository root" >&2; return 1; }
    case "$real" in "$root"/* | "$common"/*)
        echo "signing key $key lives inside the repository checkout; keep it outside" >&2
        return 1 ;;
    esac
    [[ -n "$pass" ]] && passin=(-passin "file:$pass")
    pub="$(mktemp "${TMPDIR:-/tmp}/ot-signing-pub.XXXXXX")" || return 1
    if signing_key_is_cosign "$key"; then
        command -v cosign >/dev/null 2>&1 || { rm -f "$pub"; echo "$key is a cosign key and cosign is not installed" >&2; return 1; }
        cosign public-key --key "$key" > "$pub" 2>/dev/null
    else
        openssl pkey -in "$key" "${passin[@]}" -pubout -out "$pub" 2>/dev/null
    fi
    if [[ $? -ne 0 ]]; then
        rm -f "$pub"
        echo "cannot read signing key $key (wrong passphrase file, or not a private key)" >&2
        return 1
    fi
    if ! signing_is_p256_public "$pub"; then
        rm -f "$pub"
        echo "signing key $key is not an ECDSA P-256 key" >&2
        return 1
    fi
    fp="$(signing_fingerprint "$pub")"
    rm -f "$pub"
    if ! signing_keyring_fingerprints | grep -qx "$fp"; then
        echo "signing key $key (fingerprint $fp) is not in the embedded keyring" >&2
        return 1
    fi
    return 0
}

# True when private key file $1 is a cosign key pair file (`cosign generate-key-pair`), the format the
# image-signing lane uses. Its public half is an ordinary ECDSA P-256 PEM, so one owner key can sign both
# the images (cosign) and this release file list (cosign sign-blob here, verified by openssl on the
# user's host). The cosign password comes from COSIGN_PASSWORD, cosign's own documented variable.
signing_key_is_cosign() {
    head -n 1 "$1" 2>/dev/null | grep -q 'ENCRYPTED SIGSTORE PRIVATE KEY'
}

# Sign file $1 with private key $2 (optional passphrase file $3) into $4 as a DER ECDSA signature over
# SHA-256, the form `openssl dgst -sha256 -verify` checks.
signing_sign() {
    local passin=() b64
    if signing_key_is_cosign "$2"; then
        b64="$(mktemp "${TMPDIR:-/tmp}/ot-cosign-sig.XXXXXX")" || return 1
        cosign sign-blob --key "$2" --yes --output-signature "$b64" "$1" >/dev/null 2>&1 \
            && base64 -d "$b64" > "$4"
        local rc=$?
        rm -f "$b64"
        return "$rc"
    fi
    [[ -n "${3:-}" ]] && passin=(-passin "file:$3")
    openssl dgst -sha256 -sign "$2" "${passin[@]}" -out "$4" "$1"
}
