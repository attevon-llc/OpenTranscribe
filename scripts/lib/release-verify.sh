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
#   release-artifacts.sums.sig   ECDSA P-256 / SHA-256 signature over that file (key 1)
#   release-artifacts.sums.sig2  optional second signature (key 2, only during a key rotation)
# This file fetches them, checks one signature against the embedded keyring, checks the header names
# the requested ref (a valid signature for another release is not replayable), and then accepts a
# manifest artifact only when its SHA-256 equals the signed line. Design and reasoning:
# docs/design/update_signing_plan.md.
#
# Verifier: `openssl dgst -sha256 -verify` (OpenSSL 3.0 manual, openssl-dgst(1)). ECDSA P-256 with SHA-256
# is FIPS-approved and runs in the host's own OpenSSL module.
#
# OVERRIDE: OPENTRANSCRIBE_ALLOW_UNSIGNED=true (update-full also takes --allow-unsigned). Needed for
# branch installs and releases that predate signing. Never persisted.
#
# Callers use: release_signing_begin <ref> (sets RELEASE_SIGNING_MODE=verified|unsigned, returns 1 to
# refuse), then release_signing_check_file <staged file> <manifest path> per artifact.

# Public keys that may sign a release, one PEM block per key (a `# label` line before a block is
# ignored). Add or remove keys with scripts/release/signing-keys.sh, never by hand: it keeps the
# installer's copy in step. Two keys here is a rotation window (see docs/design/update_signing_plan.md).
release_signing_keyring() {
    cat <<'OT_RELEASE_KEYRING'
OT_RELEASE_KEYRING
}

release_signing_override_active() {
    case "${OPENTRANSCRIBE_ALLOW_UNSIGNED:-}" in true | 1 | yes) return 0 ;; esac
    return 1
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

# True when some signature file in $1 verifies under some key file in $1 for the sums file $2.
release_signing_any_signature_valid() {
    local dir="$1" sums="$2" sig key out
    for sig in "$dir"/sums.sig "$dir"/sums.sig2; do
        [ -s "$sig" ] || continue
        for key in "$dir"/key*.pem; do
            [ -f "$key" ] || continue
            if out=$(openssl dgst -sha256 -verify "$key" -signature "$sig" "$sums" 2>/dev/null) &&
                [ "$out" = "Verified OK" ]; then
                return 0
            fi
        done
    done
    return 1
}

# Does the work of release_signing_verify_ref inside scratch dir $1; sets RELEASE_SIGNED_SUMS.
release_signing_verify_in_dir() {
    local dir="$1" ref="$2" base="$3" nkeys fetch=(curl -fsSL --connect-timeout 10 --max-time 30 --max-filesize 1048576)

    nkeys=$(release_signing_split_keyring "$dir")
    if [ "${nkeys:-0}" -eq 0 ]; then
        echo -e "${RED:-}❌ This copy of the script embeds no release signing key, so it cannot verify anything.${NC:-}" >&2
        return 1
    fi

    if ! "${fetch[@]}" "$base/release-artifacts.sums" -o "$dir/sums" ||
        ! "${fetch[@]}" "$base/release-artifacts.sums.sig" -o "$dir/sums.sig"; then
        echo -e "${RED:-}❌ No signed release metadata is published for '${ref}'.${NC:-}" >&2
        echo -e "   Expected: $base/release-artifacts.sums(.sig)" >&2
        echo -e "   Branches and releases older than v0.7.0 are not signed." >&2
        return 1
    fi
    # Optional: only published during a key rotation.
    "${fetch[@]}" "$base/release-artifacts.sums.sig2" -o "$dir/sums.sig2" 2>/dev/null || rm -f "$dir/sums.sig2"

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
    local ref="$1" base
    RELEASE_SIGNING_MODE=""
    RELEASE_SIGNED_SUMS=""
    if release_signing_override_active; then
        RELEASE_SIGNING_MODE=unsigned
        echo -e "${YELLOW:-}⚠️  OPENTRANSCRIBE_ALLOW_UNSIGNED is set: release files are NOT being verified.${NC:-}" >&2
        return 0
    fi
    base="${OPENTRANSCRIBE_RELEASE_ASSET_BASE:-https://github.com/attevon-llc/OpenTranscribe/releases/download/${ref//\//%2F}}"
    echo -e "${BLUE:-}🔐 Verifying the release signature for ${ref}...${NC:-}"
    if release_signing_verify_ref "$ref" "$base"; then
        RELEASE_SIGNING_MODE=verified
        echo -e "  ${GREEN:-}✓${NC:-} signature verified"
        return 0
    fi
    echo -e "${YELLOW:-}   Refusing to continue. To accept the risk anyway (branch install, or a release${NC:-}" >&2
    echo -e "${YELLOW:-}   that predates signing): set OPENTRANSCRIBE_ALLOW_UNSIGNED=true (update-full: --allow-unsigned).${NC:-}" >&2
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

# Enforcement point for the download loops: a no-op unless RELEASE_SIGNING_MODE=verified; otherwise
# refuses (returns 1, message printed) staged file $1 unless it matches the signed line for path $2.
release_signing_check_staged() {
    local rc=0
    [ "${RELEASE_SIGNING_MODE:-}" = verified ] || return 0
    release_signing_check_file "$1" "$2" || rc=$?
    case "$rc" in
        0) return 0 ;;
        1) echo -e "  ${RED:-}✗${NC:-} $2 does not match the signed release hash, refusing it" ;;
        *) echo -e "  ${RED:-}✗${NC:-} $2 is not in the signed release file list, refusing it" ;;
    esac
    return 1
}

# True when the signed list (verified mode only) has no entry for manifest path $1.
release_signing_unlisted() {
    [ "${RELEASE_SIGNING_MODE:-}" = verified ] && [ -z "$(release_signing_expected_hash "$1")" ]
}
