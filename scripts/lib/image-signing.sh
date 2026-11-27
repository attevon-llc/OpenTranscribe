#!/bin/bash
# Keyed cosign signing and verification of the published container images, in ONE place.
#
# Sourced by scripts/release/{10-preflight,80-publish,85-smoke,90-promote}.sh and by
# scripts/docker-build-push.sh (push mode), so the cosign flags cannot drift between callers.
# DEV/CI-only (scripts/lib/ is not shipped to installs; see test_release_manifest.py).
#
# Design and the measured behaviour of the pinned cosign: docs/design/container_image_signing_plan.md
# Operator guide: docs-site/docs/developer-guide/releasing.md ("Signing the published images", "Release signing key")
# User guide:     docs-site/docs/operations/verify-images.md
#
# THE RULES THIS FILE ENFORCES (cosign docs, `cosign sign --help`):
#   * sign by DIGEST (`repo@sha256:<64 hex>`), never by tag. imgsign_sign_ref and
#     imgsign_attest_sbom refuse anything else.
#   * a multi-arch index is signed with --recursive so each platform manifest carries a
#     signature as well.
#   * the signature belongs to the digest, so a tag that is later pointed at the same digest
#     (`:latest` by `imagetools create`) verifies without re-signing.
#   * keyed signing with cosign's DEFAULT signing config: the signature is uploaded to the public
#     Sigstore transparency log (Rekor). Only the digest, the signature and the PUBLIC key are
#     published, never an identity (there is no OIDC / Fulcio step with `--key`). Users verify with
#     plain `cosign verify --key <pub> <image>`.
#   * ONE keyring: every `security/keys/*.pub` is trusted for verification, so a key rotation has a
#     window where old and new releases both verify. Signing uses the one key in COSIGN_KEY, which
#     must be in that keyring. scripts/release/signing-keys.sh is the tool that edits it.
#   * every cosign call (images, SBOM attestations, the update file list) runs the exact version
#     pinned in cosign.pin; an unpinned cosign is refused.
#
# ENVIRONMENT
#   COSIGN_KEY        path to the encrypted cosign private key (signing only; mode 0600, never in
#                     the repo). The ONE private-key variable, for images and for update signing.
#   COSIGN_PASSWORD   its password (exported; read by cosign, never logged, never an argument).
#                     Required: nothing here prompts.
#   IMGSIGN_DRY_RUN=true   print the cosign commands, require no key, sign nothing
#   IMGSIGN_KEYS_DIR / IMGSIGN_PIN   path overrides (tests)
#
# Every function returns 0 on success and 1 otherwise; the callers choose the exit code.

[[ -n "${_OT_IMAGE_SIGNING_LOADED:-}" ]] && return 0
_OT_IMAGE_SIGNING_LOADED=1

_IMGSIGN_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMGSIGN_REPO_ROOT="${IMGSIGN_REPO_ROOT:-$(cd "$_IMGSIGN_LIB_DIR/../.." && pwd)}"
IMGSIGN_KEYS_DIR="${IMGSIGN_KEYS_DIR:-$IMGSIGN_REPO_ROOT/security/keys}"
IMGSIGN_PIN="${IMGSIGN_PIN:-$_IMGSIGN_LIB_DIR/cosign.pin}"

# Reasons the last imgsign_preflight / imgsign_verify_ready call refused, one per element.
IMGSIGN_PROBLEMS=()

imgsign_log() { echo "[image-signing] $*" >&2; }

imgsign_dry_run() { [[ "${IMGSIGN_DRY_RUN:-false}" == "true" ]]; }

imgsign_pinned_version() { sed -n 's/^version=//p' "$IMGSIGN_PIN" | head -n 1; }

# True when `cosign` is on PATH and is exactly the pinned release. Flags and defaults changed
# between cosign majors (v3 made a signing config the default), so an unpinned cosign is refused.
_imgsign_cosign_is_pinned() {
    local want got out
    want="$(imgsign_pinned_version)"
    if ! command -v cosign >/dev/null 2>&1; then
        IMGSIGN_PROBLEMS+=("cosign is not installed (run scripts/install-cosign.sh)")
        return 1
    fi
    out="$(cosign version 2>/dev/null)" || out=""
    got="$(sed -n 's/^GitVersion:[[:space:]]*//p' <<<"$out" | head -n 1)"
    if [[ -z "$want" || "$got" != "$want" ]]; then
        IMGSIGN_PROBLEMS+=("cosign is '${got:-unknown}', the pinned release is '${want:-unknown}' (run scripts/install-cosign.sh)")
        return 1
    fi
    return 0
}

# Public key files that verification trusts: every security/keys/*.pub, one per line.
imgsign_keyring_files() {
    local f
    for f in "$IMGSIGN_KEYS_DIR"/*.pub; do
        [[ -s "$f" ]] && printf '%s\n' "$f"
    done
    return 0
}

# Everything verification needs: the pinned cosign and at least one committed public key. No secret.
imgsign_verify_ready() {
    IMGSIGN_PROBLEMS=()
    _imgsign_cosign_is_pinned
    [[ -n "$(imgsign_keyring_files)" ]] \
        || IMGSIGN_PROBLEMS+=("no public key in ${IMGSIGN_KEYS_DIR#"$IMGSIGN_REPO_ROOT"/}/*.pub (the owner commits it once: releasing.md, Release signing key)")
    (( ${#IMGSIGN_PROBLEMS[@]} == 0 ))
}

# Add a reason to IMGSIGN_PROBLEMS when the private key FILE is unsafe: readable by group/others
# (mode > 0600) or inside the checkout (it would end up in a commit, a build context or a backup).
_imgsign_key_file_problems() {
    local key="$1" mode real root common
    mode="$(stat -c %a "$key" 2>/dev/null)" || mode=""
    if [[ -z "$mode" ]] || (( (8#$mode & 8#077) != 0 )); then
        IMGSIGN_PROBLEMS+=("COSIGN_KEY ${key} is readable by group/others (mode ${mode:-unknown}); chmod 600 it")
    fi
    real="$(realpath "$key" 2>/dev/null)" || real="$key"
    root="$(realpath "$IMGSIGN_REPO_ROOT")"
    common="$(cd "$IMGSIGN_REPO_ROOT" && realpath "$(git rev-parse --git-common-dir 2>/dev/null)/.." 2>/dev/null)" || common=""
    case "$real" in
        "$root"/*) IMGSIGN_PROBLEMS+=("COSIGN_KEY ${key} lives inside the repository checkout; keep it outside") ;;
        *) if [[ -n "$common" && "$real" == "$common"/* ]]; then
               IMGSIGN_PROBLEMS+=("COSIGN_KEY ${key} lives inside the repository checkout; keep it outside")
           fi ;;
    esac
}

# The PEM public key of the private key in COSIGN_KEY, whitespace stripped; empty on failure.
imgsign_derived_public_key() {
    cosign public-key --key "$COSIGN_KEY" 2>/dev/null | tr -d '[:space:]'
}

# Everything signing needs, checked BEFORE anything is pushed. Fails closed: a missing key is a
# refusal, never a silent unsigned release. Under IMGSIGN_DRY_RUN nothing is required.
imgsign_preflight() {
    if imgsign_dry_run; then
        imgsign_log "DRY RUN: signing would need the pinned cosign, COSIGN_KEY, COSIGN_PASSWORD and a key in ${IMGSIGN_KEYS_DIR#"$IMGSIGN_REPO_ROOT"/}"
        IMGSIGN_PROBLEMS=()
        return 0
    fi
    imgsign_verify_ready || true

    if [[ -z "${COSIGN_KEY:-}" ]]; then
        IMGSIGN_PROBLEMS+=("COSIGN_KEY is not set (path to the encrypted cosign private key)")
    elif [[ ! -r "$COSIGN_KEY" ]]; then
        IMGSIGN_PROBLEMS+=("COSIGN_KEY file is not readable: ${COSIGN_KEY}")
    else
        _imgsign_key_file_problems "$COSIGN_KEY"
    fi
    # Never prompt: a prompt behind `2>/dev/null` looks like a hang, and every later sign call
    # would ask again.
    [[ -n "${COSIGN_PASSWORD+x}" ]] \
        || IMGSIGN_PROBLEMS+=("COSIGN_PASSWORD is not set (export it; nothing prompts for it)")

    # The private key in the owner's hands must be one whose public half is committed; otherwise
    # nobody else could verify its signatures.
    if (( ${#IMGSIGN_PROBLEMS[@]} == 0 )); then
        local derived f
        derived="$(imgsign_derived_public_key)"
        if [[ -z "$derived" ]]; then
            IMGSIGN_PROBLEMS+=("cosign could not read the private key (wrong COSIGN_PASSWORD or not a cosign key)")
        else
            local found=false
            while IFS= read -r f; do
                [[ -n "$f" && "$(tr -d '[:space:]' <"$f")" == "$derived" ]] && found=true
            done < <(imgsign_keyring_files)
            [[ "$found" == true ]] \
                || IMGSIGN_PROBLEMS+=("COSIGN_KEY does not match any committed public key in ${IMGSIGN_KEYS_DIR#"$IMGSIGN_REPO_ROOT"/}/*.pub")
        fi
    fi
    (( ${#IMGSIGN_PROBLEMS[@]} == 0 ))
}

_IMGSIGN_DIGEST_REF='^[^[:space:]@]+@sha256:[0-9a-f]{64}$'

# Registry digest of a tag (the index digest for a multi-arch tag). Empty output on failure.
imgsign_digest_of() {
    docker buildx imagetools inspect "$1" --format '{{println .Manifest.Digest}}' 2>/dev/null | head -n 1
}

# Sign `repo@sha256:...` (and, being an index, every platform manifest in it).
imgsign_sign_ref() {
    local ref="$1"
    if [[ ! "$ref" =~ $_IMGSIGN_DIGEST_REF ]]; then
        imgsign_log "refusing to sign '${ref}': not a repo@sha256:<digest> reference (never sign by tag)"
        return 1
    fi
    if imgsign_dry_run; then
        imgsign_log "DRY RUN: cosign sign --key \$COSIGN_KEY --recursive --yes ${ref}"
        return 0
    fi
    cosign sign --key "$COSIGN_KEY" --recursive --yes "$ref"
}

declare -A _IMGSIGN_SIGNED=()

# Resolve a pushed tag (`repo:vX.Y.Z`) to its registry digest and sign that digest. Two tags that
# resolve to the same digest (`:vX.Y.Z` and `:latest` of one build) are signed once per process.
# For callers that did not already pin a digest (push mode); `publish` signs the digest it checked.
imgsign_sign_tag() {
    local tag="$1" digest repo
    repo="${tag%:*}"
    if imgsign_dry_run; then
        imgsign_sign_ref "${repo}@sha256:$(printf '0%.0s' {1..64})"
        return
    fi
    digest="$(imgsign_digest_of "$tag")"
    if [[ ! "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        imgsign_log "cannot read the registry digest of ${tag}"
        return 1
    fi
    [[ -z "${_IMGSIGN_SIGNED[${repo}@${digest}]:-}" ]] || return 0
    imgsign_sign_ref "${repo}@${digest}" || return 1
    _IMGSIGN_SIGNED["${repo}@${digest}"]=1
}

# Attach a CycloneDX SBOM to `repo@sha256:...` as a signed in-toto attestation.
imgsign_attest_sbom() {
    local ref="$1" sbom="$2"
    if [[ ! "$ref" =~ $_IMGSIGN_DIGEST_REF ]]; then
        imgsign_log "refusing to attest '${ref}': not a repo@sha256:<digest> reference"
        return 1
    fi
    if imgsign_dry_run; then
        imgsign_log "DRY RUN: cosign attest --key \$COSIGN_KEY --type cyclonedx --predicate ${sbom} --yes ${ref}"
        return 0
    fi
    [[ -s "$sbom" ]] || { imgsign_log "SBOM missing or empty: ${sbom}"; return 1; }
    cosign attest --key "$COSIGN_KEY" --type cyclonedx --predicate "$sbom" --yes "$ref"
}

# Sign the file $1 and write the Sigstore bundle (signature, and the Rekor entry cosign uploaded) to
# $2. cosign v3 refuses `sign-blob --output-signature` without a bundle, so the bundle is the only
# output; the caller extracts what it needs.
imgsign_sign_blob() {
    cosign sign-blob --key "$COSIGN_KEY" --yes --bundle "$2" "$1"
}

# Run `cosign <verb> --key <pub> [args] <ref>` against every key in the keyring and succeed when
# any one accepts: the rotation window has two trusted keys. $1 verb, $2 ref, rest = extra flags.
_imgsign_verify_with_keyring() {
    local verb="$1" ref="$2" out="" last="" rc f
    shift 2
    local keys=()
    mapfile -t keys < <(imgsign_keyring_files)
    if (( ${#keys[@]} == 0 )); then
        imgsign_log "no public key to verify ${ref} against"
        return 1
    fi
    for f in "${keys[@]}"; do
        rc=0
        out="$(cosign "$verb" --key "$f" "$@" "$ref" 2>&1)" || rc=$?
        (( rc == 0 )) && return 0
        last="${out##*$'\n'}"
    done
    imgsign_log "${verb} of ${ref} did NOT verify against ${#keys[@]} key(s): ${last}"
    return 1
}

# Verify a published reference against the committed public keys. Prefer a digest reference when
# the image is going to be used afterwards: a tag can move between the check and the pull.
imgsign_verify_ref() { _imgsign_verify_with_keyring verify "$1"; }

# Verify the CycloneDX SBOM attestation attached to a published reference.
imgsign_verify_attestation() { _imgsign_verify_with_keyring verify-attestation "$1" --type cyclonedx; }

# One line per published leg tag: `<component>\t<repo>:<vX.Y.Z>-<cap>-<arch>`.
# Args: $1 version · $2 repos_tsv (component<TAB>repo) · $3 list-platforms output.
# `blackwell` never carries :vX.Y.Z and is skipped, exactly as 80-publish.sh does.
imgsign_leg_refs() {
    local version="$1" repos_tsv="$2" platform_tsv="$3"
    local -A repo_of=()
    local component repo capability platforms plat
    while IFS=$'\t' read -r component repo; do
        [[ -n "$component" ]] && repo_of["$component"]="$repo"
    done <<<"$repos_tsv"
    while IFS=$'\t' read -r component capability platforms; do
        [[ -n "$component" && "$component" != "blackwell" && -n "${repo_of[$component]:-}" ]] || continue
        local -a plats
        IFS=',' read -r -a plats <<<"$platforms"
        for plat in "${plats[@]}"; do
            [[ -n "$plat" ]] && printf '%s\t%s:%s-%s-%s\n' "$component" "${repo_of[$component]}" "$version" "$capability" "${plat#linux/}"
        done
    done <<<"$platform_tsv"
}
