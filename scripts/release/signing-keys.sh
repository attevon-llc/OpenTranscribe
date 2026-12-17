#!/bin/bash
# THE one tool for the release signing keyring (docs/design/update_signing_plan.md,
# developer-guide/releasing.md, "Release signing key").
#
# The public keys live in security/keys/*.pub (ECDSA P-256 PEM from `cosign generate-key-pair`; the
# first is cosign.pub). That directory is the keyring for BOTH signing paths and the single source of
# truth: the container images are verified against every key in it (scripts/lib/image-signing.sh), and
# the keyring embedded in scripts/lib/release-verify.sh, the verbatim copy of that library in
# setup-opentranscribe.sh, and opentranscribe.sh's own keyring and verifier pin
# (OT_RELEASE_VERIFY_SHA256, see its "release verifier" section) are GENERATED from it by `sync`;
# `check` fails when any of them differs.
#
# Rotation: `add-public <new.pub>` opens the window (both keys verify), releases keep being signed by
# the one key in COSIGN_KEY, `remove <old fingerprint>` closes it. See releasing.md.
#
# Usage:
#   signing-keys.sh add-public <pubkey.pem>   copy a public key into security/keys/, then sync
#   signing-keys.sh remove <fingerprint>      delete a key's file (end of a rotation window), then sync
#   signing-keys.sh list                      fingerprints of the embedded keys
#   signing-keys.sh sync                      regenerate the keyrings, the installer copy and the manager pin
#   signing-keys.sh check                     keyring non-empty, all P-256, equal to security/keys, installer
#                                             identical, manager keyring and pin current
#
# This tool never handles a private key. Exit: 0 ok | 1 check failed | 2 misuse.

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
# shellcheck source=scripts/release/signing-lib.sh
source "$SCRIPT_DIR/signing-lib.sh"
SIGNING_INSTALLER="$REPO_ROOT/setup-opentranscribe.sh"
SIGNING_MANAGER="$REPO_ROOT/opentranscribe.sh"
MANAGER_PIN_VAR=OT_RELEASE_VERIFY_SHA256
KEYS_DIR="$REPO_ROOT/security/keys"

BEGIN_MARK='# --- BEGIN release-verify (verbatim copy of scripts/lib/release-verify.sh, minus its shebang) ---'
END_MARK='# --- END release-verify ---'

usage() { sed -n '2,/^$/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; }

# The verifier library minus its shebang: exactly what the installer embeds.
verify_body() { tail -n +2 "$SIGNING_VERIFY_LIB"; }

installer_block() {
    awk -v b="$BEGIN_MARK" -v e="$END_MARK" '$0 == e { on = 0 } on { print } $0 == b { on = 1 }' "$SIGNING_INSTALLER"
}

# Public key files in security/keys, in a stable order (cosign.pub first).
key_files() {
    local f
    [[ -d "$KEYS_DIR" ]] || return 0
    for f in "$KEYS_DIR"/*.pub; do
        [[ -f "$f" ]] && printf '%s\n' "$f"
    done
}

# The keyring heredoc body generated from security/keys/*.pub.
keyring_body() {
    local f
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        printf '# %s, fingerprint %s\n' "$(basename "$f")" "$(signing_fingerprint "$f")"
        openssl pkey -pubin -in "$f"
    done < <(key_files)
}

# The body of the (first) keyring heredoc of file $1.
keyring_of() {
    awk '/^OT_RELEASE_KEYRING$/ { exit } on { print } /<<.OT_RELEASE_KEYRING.$/ { on = 1 }' "$1"
}

# Rewrite the keyring heredoc body of file $1 with the contents of file $2.
write_keyring() {
    local tmp
    tmp="$(mktemp)"
    awk -v f="$2" '
        /<<.OT_RELEASE_KEYRING.$/ { print; while ((getline line < f) > 0) print line; skip = 1; next }
        /^OT_RELEASE_KEYRING$/ { skip = 0 }
        !skip { print }' "$1" >"$tmp"
    cat "$tmp" >"$1"
    rm -f "$tmp"
}

# The verifier digest the manager pins, computed by the manager's own ot_verifier_digest so the stamp
# and the runtime check cannot normalise the library differently.
manager_digest() {
    local fn
    fn="$(sed -n '/^ot_verifier_digest()/,/^}/p' "$SIGNING_MANAGER")"
    [[ -n "$fn" ]] || return 1
    bash -c "$fn"$'\n''ot_verifier_digest "$1"' _ "$SIGNING_VERIFY_LIB"
}

manager_pin() {
    sed -n "s/^${MANAGER_PIN_VAR}=\"\([0-9a-f]*\)\"\$/\1/p" "$SIGNING_MANAGER"
}

# Copy the library, with its keyring regenerated from security/keys, into the installer's markers, and
# give the manager the same keyring and the library's digest.
cmd_sync() {
    grep -qxF "$BEGIN_MARK" "$SIGNING_INSTALLER" && grep -qxF "$END_MARK" "$SIGNING_INSTALLER" || {
        echo "installer has no release-verify markers" >&2; return 2
    }
    grep -q "<<'OT_RELEASE_KEYRING'\$" "$SIGNING_MANAGER" && grep -q "^${MANAGER_PIN_VAR}=" "$SIGNING_MANAGER" || {
        echo "opentranscribe.sh has no release keyring or ${MANAGER_PIN_VAR} line" >&2; return 2
    }
    local tmp body ring digest
    tmp="$(mktemp)" body="$(mktemp)" ring="$(mktemp)"
    keyring_body >"$ring"
    write_keyring "$SIGNING_VERIFY_LIB" "$ring"
    write_keyring "$SIGNING_MANAGER" "$ring"
    digest="$(manager_digest)" && [[ ${#digest} -eq 64 ]] || {
        echo "could not compute the verifier digest with opentranscribe.sh's ot_verifier_digest" >&2
        rm -f "$tmp" "$body" "$ring"
        return 2
    }
    sed "s/^${MANAGER_PIN_VAR}=.*/${MANAGER_PIN_VAR}=\"${digest}\"/" "$SIGNING_MANAGER" >"$tmp"
    cat "$tmp" >"$SIGNING_MANAGER"
    verify_body >"$body"
    awk -v b="$BEGIN_MARK" -v e="$END_MARK" -v f="$body" '
        $0 == b { print; while ((getline line < f) > 0) print line; skip = 1; next }
        $0 == e { skip = 0 }
        !skip { print }' "$SIGNING_INSTALLER" >"$tmp"
    cat "$tmp" >"$SIGNING_INSTALLER"
    rm -f "$tmp" "$body" "$ring"
}

cmd_list() { signing_keyring_fingerprints; }

# The file in security/keys holding fingerprint $1, or nothing.
key_file_for() {
    local f
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        [[ "$(signing_fingerprint "$f")" == "$1" ]] && {
            printf '%s\n' "$f"; return 0
        }
    done < <(key_files)
    return 0
}

cmd_add_public() {
    local pub="${1:?add-public needs a public key file}" fp target
    signing_is_p256_public "$pub" || {
        echo "$pub is not an ECDSA P-256 public key" >&2; return 1
    }
    fp="$(signing_fingerprint "$pub")"
    if [[ -n "$(key_file_for "$fp")" ]]; then
        echo "key $fp is already in security/keys" >&2
        return 1
    fi
    mkdir -p "$KEYS_DIR"
    # The first key is cosign.pub; a rotation key gets its own file until the old one is removed.
    target="$KEYS_DIR/cosign.pub"
    [[ ! -e "$target" ]] || target="$KEYS_DIR/release-${fp:0:12}.pub"
    openssl pkey -pubin -in "$pub" -out "$target" || return 1
    cmd_sync || return $?
    echo "added $fp as ${target#"$REPO_ROOT"/}"
}

cmd_remove() {
    local want="${1:?remove needs a fingerprint}" file
    file="$(key_file_for "$want")"
    if [[ -z "$file" ]]; then
        echo "no key with fingerprint $want in security/keys" >&2
        return 1
    fi
    rm -f "$file"
    # The surviving key of a finished rotation takes the primary name, so `cosign.pub` stays the
    # file users are told to verify with.
    local left=()
    mapfile -t left < <(key_files)
    if [[ ! -e "$KEYS_DIR/cosign.pub" && ${#left[@]} -eq 1 ]]; then
        mv "${left[0]}" "$KEYS_DIR/cosign.pub"
    fi
    cmd_sync || return $?
    echo "removed $want"
}

cmd_check() {
    local rc=0 fp dir key
    if [[ -z "$(signing_keyring_fingerprints)" ]]; then
        echo "keyring: EMPTY (no release can be signed or verified)" >&2
        rc=1
    fi
    dir="$(mktemp -d)"
    release_signing_split_keyring "$dir" >/dev/null
    for key in "$dir"/key*.pem; do
        [[ -f "$key" ]] || continue
        fp="$(signing_fingerprint "$key")"
        if [[ -z "$fp" ]] || ! signing_is_p256_public "$key"; then
            echo "keyring: $(basename "$key") is not a valid ECDSA P-256 public key" >&2
            rc=1
        fi
    done
    rm -rf "$dir"
    if [[ "$(key_files | while IFS= read -r f; do [[ -n "$f" ]] && signing_fingerprint "$f"; done | sort)" != "$(signing_keyring_fingerprints | sort)" ]]; then
        echo "keyring: the embedded keys differ from security/keys/*.pub (run: signing-keys.sh sync)" >&2
        rc=1
    fi
    if ! diff <(verify_body) <(installer_block) >/dev/null; then
        echo "installer: embedded verifier differs from scripts/lib/release-verify.sh (run: signing-keys.sh sync)" >&2
        rc=1
    fi
    if ! diff <(keyring_of "$SIGNING_VERIFY_LIB") <(keyring_of "$SIGNING_MANAGER") >/dev/null; then
        echo "manager: opentranscribe.sh's keyring differs from scripts/lib/release-verify.sh's (run: signing-keys.sh sync)" >&2
        rc=1
    fi
    if [[ -z "$(manager_pin)" || "$(manager_pin)" != "$(manager_digest)" ]]; then
        echo "manager: ${MANAGER_PIN_VAR} is not the digest of scripts/lib/release-verify.sh (run: signing-keys.sh sync)" >&2
        rc=1
    fi
    ((rc == 0)) && echo "keyring ok: $(signing_keyring_fingerprints | wc -l) key(s), installer copy identical, manager pin current"
    return "$rc"
}

case "${1:-}" in
    add-public)
        shift
        cmd_add_public "$@"
        ;;
    remove)
        shift
        cmd_remove "$@"
        ;;
    list) cmd_list ;;
    sync) cmd_sync ;;
    check) cmd_check ;;
    -h | --help | "")
        usage; exit 2
        ;;
    *)
        echo "unknown command: $1" >&2
        usage; exit 2
        ;;
esac
