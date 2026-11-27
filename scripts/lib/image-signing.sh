#!/bin/bash
# Keyed cosign signing and verification of the published container images, in ONE place.
#
# Sourced by scripts/release/{10-preflight,80-publish,85-smoke,90-promote}.sh and by
# scripts/docker-build-push.sh (push mode), so the cosign flags cannot drift between callers.
# DEV/CI-only (scripts/lib/ is not shipped to installs; see test_release_manifest.py).
#
# Design and the measured behaviour of the pinned cosign: docs/design/container_image_signing_plan.md
# Operator guide: docs-site/docs/developer-guide/releasing.md ("Signing the published images")
# User guide:     docs-site/docs/operations/verify-images.md
#
# THE RULES THIS FILE ENFORCES (cosign docs, `cosign sign --help`):
#   * sign by DIGEST (`repo@sha256:<64 hex>`), never by tag. imgsign_sign_ref and
#     imgsign_attest_sbom refuse anything else.
#   * a multi-arch index is signed with --recursive so each platform manifest carries a
#     signature as well.
#   * the signature belongs to the digest, so a tag that is later pointed at the same digest
#     (`:latest` by `imagetools create`) verifies without re-signing.
#   * keyed signing with no Sigstore services: the committed empty signing config
#     (security/keys/signing-config.json) is passed as --signing-config. Nothing is written to a
#     transparency log, so verification uses --insecure-ignore-tlog and trusts the committed
#     public key alone.
#
# ENVIRONMENT
#   COSIGN_KEY        path to the encrypted cosign private key (signing only; never in the repo)
#   COSIGN_PASSWORD   its password (exported; read by cosign, never logged, never an argument)
#   IMGSIGN_DRY_RUN=true   print the cosign commands, require no key, sign nothing
#   IMGSIGN_COSIGN_ARGS    extra cosign flags (test-only, e.g. --allow-http-registry)
#   IMGSIGN_PUBKEY / IMGSIGN_CONFIG / IMGSIGN_PIN   path overrides (tests)
#
# Every function returns 0 on success and 1 otherwise; the callers choose the exit code.

[[ -n "${_OT_IMAGE_SIGNING_LOADED:-}" ]] && return 0
_OT_IMAGE_SIGNING_LOADED=1

_IMGSIGN_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMGSIGN_REPO_ROOT="${IMGSIGN_REPO_ROOT:-$(cd "$_IMGSIGN_LIB_DIR/../.." && pwd)}"
IMGSIGN_PUBKEY="${IMGSIGN_PUBKEY:-$IMGSIGN_REPO_ROOT/security/keys/cosign.pub}"
IMGSIGN_CONFIG="${IMGSIGN_CONFIG:-$IMGSIGN_REPO_ROOT/security/keys/signing-config.json}"
IMGSIGN_PIN="${IMGSIGN_PIN:-$_IMGSIGN_LIB_DIR/cosign.pin}"

# Reasons the last imgsign_preflight / imgsign_verify_ready call refused, one per element.
IMGSIGN_PROBLEMS=()

imgsign_log() { echo "[image-signing] $*" >&2; }

imgsign_dry_run() { [[ "${IMGSIGN_DRY_RUN:-false}" == "true" ]]; }

imgsign_pinned_version() { sed -n 's/^version=//p' "$IMGSIGN_PIN" | head -n 1; }

# Run cosign, appending the test-only IMGSIGN_COSIGN_ARGS (word-split on purpose). Nothing is
# appended when it is unset: an empty-string argument would reach cosign as a positional.
_imgsign_cosign() {
    local extra=()
    if [[ -n "${IMGSIGN_COSIGN_ARGS:-}" ]]; then
        read -r -a extra <<<"$IMGSIGN_COSIGN_ARGS"
    fi
    cosign "$@" ${extra[@]+"${extra[@]}"}
}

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

# Everything verification needs: the pinned cosign and the committed public key. No secret.
imgsign_verify_ready() {
    IMGSIGN_PROBLEMS=()
    _imgsign_cosign_is_pinned
    [[ -s "$IMGSIGN_PUBKEY" ]] \
        || IMGSIGN_PROBLEMS+=("public key missing: ${IMGSIGN_PUBKEY#"$IMGSIGN_REPO_ROOT"/} (the owner commits it once: releasing.md, Signing the published images)")
    (( ${#IMGSIGN_PROBLEMS[@]} == 0 ))
}

# Everything signing needs, checked BEFORE anything is pushed. Fails closed: a missing key is a
# refusal, never a silent unsigned release. Under IMGSIGN_DRY_RUN nothing is required.
imgsign_preflight() {
    if imgsign_dry_run; then
        imgsign_log "DRY RUN: signing would need the pinned cosign, COSIGN_KEY, COSIGN_PASSWORD and ${IMGSIGN_PUBKEY#"$IMGSIGN_REPO_ROOT"/}"
        IMGSIGN_PROBLEMS=()
        return 0
    fi
    imgsign_verify_ready || true

    if [[ -z "${COSIGN_KEY:-}" ]]; then
        IMGSIGN_PROBLEMS+=("COSIGN_KEY is not set (path to the encrypted cosign private key)")
    elif [[ ! -r "$COSIGN_KEY" ]]; then
        IMGSIGN_PROBLEMS+=("COSIGN_KEY file is not readable: ${COSIGN_KEY}")
    fi
    if [[ -z "${COSIGN_PASSWORD+x}" && ! -t 0 ]]; then
        IMGSIGN_PROBLEMS+=("COSIGN_PASSWORD is not set and there is no terminal to prompt on")
    fi

    # The private key in the owner's hands must be the one whose public half is committed;
    # otherwise every signature would be unverifiable by everyone else. cosign prints the public
    # key for a private key (cosign public-key --key).
    if (( ${#IMGSIGN_PROBLEMS[@]} == 0 )); then
        local derived committed
        derived="$(cosign public-key --key "$COSIGN_KEY" 2>/dev/null | tr -d '[:space:]')" || derived=""
        committed="$(tr -d '[:space:]' <"$IMGSIGN_PUBKEY")"
        if [[ -z "$derived" ]]; then
            IMGSIGN_PROBLEMS+=("cosign could not read the private key (wrong COSIGN_PASSWORD or not a cosign key)")
        elif [[ "$derived" != "$committed" ]]; then
            IMGSIGN_PROBLEMS+=("COSIGN_KEY does not match the committed public key ${IMGSIGN_PUBKEY#"$IMGSIGN_REPO_ROOT"/}")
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
        imgsign_log "DRY RUN: cosign sign --key \$COSIGN_KEY --signing-config ${IMGSIGN_CONFIG#"$IMGSIGN_REPO_ROOT"/} --recursive --yes ${ref}"
        return 0
    fi
    _imgsign_cosign sign --key "$COSIGN_KEY" --signing-config "$IMGSIGN_CONFIG" --recursive --yes "$ref"
}

declare -A _IMGSIGN_SIGNED=()

# Resolve a pushed tag (`repo:vX.Y.Z`) to its registry digest and sign that digest. Two tags that
# resolve to the same digest (`:vX.Y.Z` and `:latest` of one build) are signed once per process.
imgsign_sign_tag() {
    local tag="$1" digest repo
    if imgsign_dry_run; then
        imgsign_sign_ref "${tag%%:*}@sha256:$(printf '0%.0s' {1..64})"
        return
    fi
    digest="$(imgsign_digest_of "$tag")"
    if [[ ! "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        imgsign_log "cannot read the registry digest of ${tag}"
        return 1
    fi
    repo="${tag%:*}"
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
    _imgsign_cosign attest --key "$COSIGN_KEY" --signing-config "$IMGSIGN_CONFIG" \
        --type cyclonedx --predicate "$sbom" --yes "$ref"
}

# Verify a published reference (tag or digest) against the committed public key. cosign resolves
# a tag to its digest and checks the signature payload against it.
imgsign_verify_ref() {
    local ref="$1" out rc=0
    out="$(_imgsign_cosign verify --key "$IMGSIGN_PUBKEY" --insecure-ignore-tlog=true "$ref" 2>&1)" || rc=$?
    if (( rc != 0 )); then
        imgsign_log "signature of ${ref} did NOT verify: ${out##*$'\n'}"
    fi
    return "$rc"
}

# Verify the CycloneDX SBOM attestation attached to a published reference.
imgsign_verify_attestation() {
    local ref="$1" out rc=0
    out="$(_imgsign_cosign verify-attestation --key "$IMGSIGN_PUBKEY" --insecure-ignore-tlog=true \
        --type cyclonedx "$ref" 2>&1)" || rc=$?
    if (( rc != 0 )); then
        imgsign_log "SBOM attestation of ${ref} did NOT verify: ${out##*$'\n'}"
    fi
    return "$rc"
}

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
