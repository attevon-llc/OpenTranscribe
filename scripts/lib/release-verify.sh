#!/bin/bash
# Release signature verification, sourced by opentranscribe.sh (update-full) and embedded verbatim in
# setup-opentranscribe.sh (a standalone `curl | bash` file cannot source a helper). The installer's copy
# sits between its release-verify BEGIN/END markers; `scripts/release/signing-keys.sh sync` rewrites it
# and test_release_signing_verify.py fails when the two differ.
#
# WHAT IS VERIFIED
#
# The release pipeline publishes, as GitHub Release assets of the tag:
#   release-artifacts.sums       "# opentranscribe-release-sums v1 <tag>" then "<sha256>  <path>" lines
#   release-artifacts.sums.sig   ECDSA P-256 / SHA-256 signature over that file, by ONE key of the keyring
#                                (the same signature is recorded in the public Sigstore log, Rekor)
# This file fetches them, checks the signature against every key of the embedded keyring, checks the header names
# the requested ref (a valid signature for another release is not replayable as it), and then accepts a
# manifest artifact only when its SHA-256 equals the signed line. Design and reasoning:
# docs/design/update_signing_plan.md.
#
# Verifier: `openssl dgst -sha256 -verify` (OpenSSL 3.0 manual, openssl-dgst(1)). ECDSA P-256 with SHA-256
# is FIPS-approved and runs in the host's own OpenSSL module.
#
# OVERRIDE (apt --allow-unauthenticated / dnf --nogpgcheck style): per invocation, never remembered.
# It covers ONE case only: the release publishes NO signed metadata at all (a branch, or a release before
# 0.7.0). Signed metadata that is present but invalid, a missing signature, an unreachable server, a hash
# mismatch or an unlisted file are refused with or without it.
#   * RELEASE_ALLOW_UNSIGNED=1   set by the --allow-unsigned flag of update-full and of the installer
#   * OPENTRANSCRIBE_ALLOW_UNSIGNED=<ref>   the release harness only: honoured for exactly that ref, so a
#     leftover export cannot cover another release. update-full ignores it.
#
# MODE: RELEASE_SIGNING_MODE is `verified` (signed list fetched and checked) or `unsigned` (override used
# for an unsigned ref). Anything else, including unset, is refused by every enforcement function below.
#
# Callers: release_signing_begin <ref> (sets the mode, returns 1 to refuse); per artifact
# release_signing_unlisted / release_signing_check_staged; then release_stage_commit (or _discard).

# Public keys that may sign a release, one PEM block per key (a `# label` line before a block is
# ignored). Add or remove keys with scripts/release/signing-keys.sh, never by hand: it keeps the
# installer's copy in step. Two keys here is a rotation window (see docs/design/update_signing_plan.md).
release_signing_keyring() {
    cat <<'OT_RELEASE_KEYRING'
# cosign.pub, fingerprint bc42333956c602c0a63596fe871e79ec81848b5ace274b8c01fdf8ad22129346
-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEAuc52F5BTVLbVi9hkQTAkT3cIdFM
FfCH4UHvWpynis+XAOJMNEyUY0ItwRipe8/49R7wqdvzxBr+NSckDFpNLA==
-----END PUBLIC KEY-----
OT_RELEASE_KEYRING
}

# True when the override applies to ref $1.
release_signing_override_active() {
    [ "${RELEASE_ALLOW_UNSIGNED:-0}" = 1 ] || [ "${OPENTRANSCRIBE_ALLOW_UNSIGNED:-}" = "$1" ]
}

# Write the keyring into $1 as key1.pem, key2.pem, ...; prints how many.
release_signing_split_keyring() {
    release_signing_keyring | awk -v d="$1" '
        /-----BEGIN PUBLIC KEY-----/ { n++; f = sprintf("%s/key%d.pem", d, n); on = 1 }
        on { print > f }
        /-----END PUBLIC KEY-----/ { on = 0; close(f) }
        END { print n + 0 }'
}

release_sha256() {
    openssl dgst -sha256 "$1" 2>/dev/null | awk '{print $NF}'
}

# True when the signature $1/sums.sig verifies under some key file $1/key*.pem for the sums file $2.
release_signing_any_signature_valid() {
    local dir="$1" sums="$2" sig="$1/sums.sig" key out
    [ -s "$sig" ] || return 1
    for key in "$dir"/key*.pem; do
        [ -f "$key" ] || continue
        if out=$(openssl dgst -sha256 -verify "$key" -signature "$sig" "$sums" 2>/dev/null) &&
            [ "$out" = "Verified OK" ]; then
            return 0
        fi
    done
    return 1
}

# GET $1 into file $2 over https only; prints the HTTP status (000 when the transfer failed).
release_signing_get() {
    curl -sSL --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 30 \
        --max-filesize 1048576 -o "$2" -w '%{http_code}' "$1" 2>/dev/null || true
}

# Does the work of release_signing_verify_ref inside scratch dir $1; sets RELEASE_SIGNED_SUMS.
# Returns 0 verified, 10 the release publishes no signed metadata, 1 anything else (refuse).
release_signing_verify_in_dir() {
    local dir="$1" ref="$2" base="$3" nkeys code

    code=$(release_signing_get "$base/release-artifacts.sums" "$dir/sums")
    case "$code" in
        404) return 10 ;;
        200) ;;
        *)
            echo -e "${RED:-}❌ Could not read the signed release metadata for '${ref}' (HTTP ${code}).${NC:-}" >&2
            echo -e "   Expected: $base/release-artifacts.sums" >&2
            return 1
            ;;
    esac
    nkeys=$(release_signing_split_keyring "$dir")
    if [ "${nkeys:-0}" -eq 0 ]; then
        echo -e "${RED:-}❌ This copy of the script embeds no release signing key, so it cannot verify anything.${NC:-}" >&2
        return 1
    fi
    code=$(release_signing_get "$base/release-artifacts.sums.sig" "$dir/sums.sig")
    if [ "$code" != 200 ]; then
        echo -e "${RED:-}❌ The release metadata for '${ref}' is published WITHOUT its signature (HTTP ${code}).${NC:-}" >&2
        return 1
    fi

    if ! release_signing_any_signature_valid "$dir" "$dir/sums"; then
        echo -e "${RED:-}❌ The signature on the release metadata for '${ref}' is INVALID.${NC:-}" >&2
        echo -e "   It does not verify under any key embedded in this script. Do not install; report it." >&2
        return 1
    fi

    if [ "$(head -n 1 "$dir/sums")" != "# opentranscribe-release-sums v1 ${ref}" ]; then
        echo -e "${RED:-}❌ The signed metadata does not describe '${ref}' (replayed from another release?).${NC:-}" >&2
        return 1
    fi

    RELEASE_SIGNED_SUMS=$(cat "$dir/sums")
    return 0
}

# Fetch and verify the signed sums for $1 (ref) from $2 (asset base URL). Sets RELEASE_SIGNED_SUMS.
# Same return codes as release_signing_verify_in_dir.
release_signing_verify_ref() {
    local ref="$1" base="$2" dir rc=0
    RELEASE_SIGNED_SUMS=""
    if ! command -v openssl >/dev/null 2>&1; then
        echo -e "${RED:-}❌ openssl is required to verify the release signature and was not found.${NC:-}" >&2
        return 1
    fi
    dir=$(mktemp -d "${TMPDIR:-/tmp}/ot-release-verify.XXXXXX") || return 1
    release_signing_verify_in_dir "$dir" "$ref" "$base" || rc=$?
    rm -rf "$dir"
    return "$rc"
}

release_signing_begin() {
    local ref="$1" base rc=0
    RELEASE_SIGNING_MODE=""
    RELEASE_SIGNED_SUMS=""
    base="${OPENTRANSCRIBE_RELEASE_ASSET_BASE:-https://github.com/attevon-llc/OpenTranscribe/releases/download/${ref//\//%2F}}"
    echo -e "${BLUE:-}🔐 Verifying the release signature for ${ref}...${NC:-}"
    release_signing_verify_ref "$ref" "$base" || rc=$?
    if [ "$rc" -eq 0 ]; then
        RELEASE_SIGNING_MODE=verified
        echo -e "  ${GREEN:-}✓${NC:-} signature verified"
        return 0
    fi
    if [ "$rc" -eq 10 ]; then
        if release_signing_override_active "$ref"; then
            RELEASE_SIGNING_MODE=unsigned
            echo -e "${YELLOW:-}⚠️  '${ref}' publishes no signed metadata; --allow-unsigned: its files are NOT verified.${NC:-}" >&2
            return 0
        fi
        echo -e "${RED:-}❌ No signed release metadata is published for '${ref}'.${NC:-}" >&2
        echo -e "   Branches and releases older than v0.7.0 are not signed." >&2
        echo -e "${YELLOW:-}   To accept the risk for this run only: --allow-unsigned.${NC:-}" >&2
    fi
    return 1
}

# The signed SHA-256 for manifest path $1, or nothing.
release_signing_expected_hash() {
    RS_PATH="$1" awk '$1 !~ /^#/ && $2 == ENVIRON["RS_PATH"] { print $1; exit }' <<<"$RELEASE_SIGNED_SUMS"
}

# Compare staged file $1 with the signed hash of manifest path $2.
# Returns 0 match, 1 mismatch, 2 the path is not in the signed list.
release_signing_check_file() {
    local expected actual
    expected=$(release_signing_expected_hash "$2")
    [ -n "$expected" ] || return 2
    actual=$(release_sha256 "$1")
    [ "$actual" = "$expected" ] || return 1
    return 0
}

# Enforcement point for the download loops. Fails CLOSED: only `unsigned` (a deliberate override for an
# unsigned ref) and `verified` pass; an unset or unknown mode means nobody called release_signing_begin.
# Refuses (returns 1, message printed) staged file $1 unless it matches the signed line for path $2.
release_signing_check_staged() {
    local rc=0
    case "${RELEASE_SIGNING_MODE:-}" in
        unsigned) return 0 ;;
        verified) ;;
        *)
            echo -e "  ${RED:-}✗${NC:-} $2: release verification was not initialised, refusing it" >&2
            return 1
            ;;
    esac
    release_signing_check_file "$1" "$2" || rc=$?
    case "$rc" in
        0) return 0 ;;
        1) echo -e "  ${RED:-}✗${NC:-} $2 does not match the signed release hash, refusing it" ;;
        *) echo -e "  ${RED:-}✗${NC:-} $2 is not in the signed release file list, refusing it" ;;
    esac
    return 1
}

# True when path $1 must not be fetched: verified mode and the signed list has no entry for it, or the
# mode is not one this file sets (fails closed).
release_signing_unlisted() {
    case "${RELEASE_SIGNING_MODE:-}" in
        unsigned) return 1 ;;
        verified) [ -z "$(release_signing_expected_hash "$1")" ] ;;
        *) return 0 ;;
    esac
}

# Two-phase install: every artifact is staged as <path>.new and verified first; nothing replaces a live
# file until release_stage_commit, so a failure leaves the previous install exactly as it was.
RELEASE_STAGED=()

# Record that <path>.new is staged ($1 path, $2 manifest flags).
release_stage_add() {
    RELEASE_STAGED+=("$1|$2")
}

# Delete every staged file; nothing was installed.
release_stage_discard() {
    local entry
    for entry in ${RELEASE_STAGED[@]+"${RELEASE_STAGED[@]}"}; do
        rm -f "${entry%%|*}.new"
    done
    RELEASE_STAGED=()
}

# Replace the live files with the staged ones (a rename each, on the same filesystem).
release_stage_commit() {
    local entry path
    for entry in ${RELEASE_STAGED[@]+"${RELEASE_STAGED[@]}"}; do
        path="${entry%%|*}"
        case ",${entry#*|}," in *,exec,*) chmod +x "$path.new" ;; esac
        mv -f "$path.new" "$path"
    done
    RELEASE_STAGED=()
}
