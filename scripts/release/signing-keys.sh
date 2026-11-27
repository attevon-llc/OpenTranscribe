#!/bin/bash
# Release signing key tooling (docs/design/update_signing_plan.md, developer-guide/releasing.md).
#
# The public keys live in security/keys/*.pub (ECDSA P-256 PEM; cosign.pub, the cosign key pair that also
# signs the container images, is the primary one). That directory is the single source of truth: the
# keyring embedded in scripts/lib/release-verify.sh and the verbatim copy of that library in
# setup-opentranscribe.sh are GENERATED from it by `sync`, and `check` fails when they differ.
#
# Usage:
#   signing-keys.sh generate <dir> [--passphrase-file FILE]   new ECDSA P-256 key under <dir>, OUTSIDE the repo
#   signing-keys.sh add-public <pubkey.pem>                    copy a public key into security/keys/, then sync
#   signing-keys.sh remove <fingerprint>                       delete a key's file (end of a rotation window), then sync
#   signing-keys.sh list                                       fingerprints of the embedded keys
#   signing-keys.sh sync                                       regenerate the embedded keyring and the installer copy
#   signing-keys.sh check                                      keyring non-empty, all P-256, equal to security/keys, installer identical
#
# The private key is only ever written by `generate`, to a 0600 file in a directory you name; this tool
# never prints it and never writes it into the repo. Exit: 0 ok | 1 check failed | 2 misuse.

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
# shellcheck source=scripts/release/signing-lib.sh
source "$SCRIPT_DIR/signing-lib.sh"
SIGNING_INSTALLER="$REPO_ROOT/setup-opentranscribe.sh"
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

# Copy the library, with its keyring regenerated from security/keys, into the installer's markers.
cmd_sync() {
    grep -qxF "$BEGIN_MARK" "$SIGNING_INSTALLER" && grep -qxF "$END_MARK" "$SIGNING_INSTALLER" || {
        echo "installer has no release-verify markers" >&2; return 2; }
    local tmp body ring
    tmp="$(mktemp)" body="$(mktemp)" ring="$(mktemp)"
    keyring_body > "$ring"
    awk -v f="$ring" '
        /<<.OT_RELEASE_KEYRING.$/ { print; while ((getline line < f) > 0) print line; skip = 1; next }
        /^OT_RELEASE_KEYRING$/ { skip = 0 }
        !skip { print }' "$SIGNING_VERIFY_LIB" > "$tmp"
    cat "$tmp" > "$SIGNING_VERIFY_LIB"
    verify_body > "$body"
    awk -v b="$BEGIN_MARK" -v e="$END_MARK" -v f="$body" '
        $0 == b { print; while ((getline line < f) > 0) print line; skip = 1; next }
        $0 == e { skip = 0 }
        !skip { print }' "$SIGNING_INSTALLER" > "$tmp"
    cat "$tmp" > "$SIGNING_INSTALLER"
    rm -f "$tmp" "$body" "$ring"
}

cmd_list() { signing_keyring_fingerprints; }

# The file in security/keys holding fingerprint $1, or nothing.
key_file_for() {
    local f
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        [[ "$(signing_fingerprint "$f")" == "$1" ]] && { printf '%s\n' "$f"; return 0; }
    done < <(key_files)
    return 0
}

cmd_add_public() {
    local pub="${1:?add-public needs a public key file}" fp target
    signing_is_p256_public "$pub" || { echo "$pub is not an ECDSA P-256 public key" >&2; return 1; }
    fp="$(signing_fingerprint "$pub")"
    if [[ -n "$(key_file_for "$fp")" ]]; then
        echo "key $fp is already in security/keys" >&2
        return 1
    fi
    mkdir -p "$KEYS_DIR"
    # The first key is the shared cosign key pair's public half; a rotation key gets its own file.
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
    cmd_sync || return $?
    echo "removed $want"
}

cmd_generate() {
    local dir="${1:?generate needs a target directory}" pass="" stamp key pub real root common passout=() passin=()
    shift
    if [[ "${1:-}" == --passphrase-file ]]; then pass="${2:?--passphrase-file needs a file}"; fi
    real="$(realpath -m "$dir")"
    root="$(realpath "$REPO_ROOT")"
    common="$(signing_main_checkout)"
    [[ -n "$common" ]] || { echo "cannot resolve the repository root" >&2; return 2; }
    case "$real" in "$root" | "$root"/* | "$common" | "$common"/*)
        echo "refusing to create a private key inside the repository: $real" >&2
        return 2 ;;
    esac
    mkdir -p "$real"
    stamp="$(date -u +%Y%m%d)"
    key="$real/release-signing-$stamp.key"
    pub="$real/release-signing-$stamp.pub.pem"
    [[ ! -e "$key" ]] || { echo "$key already exists; not overwriting" >&2; return 2; }
    [[ -n "$pass" ]] && passout=(-passout "file:$pass") && passin=(-passin "file:$pass")
    umask 077
    # Encrypted PKCS#8 (AES-256). Without --passphrase-file, openssl prompts on the terminal.
    openssl ecparam -name prime256v1 -genkey -noout | openssl pkcs8 -topk8 -v2 aes-256-cbc "${passout[@]}" -out "$key" || return 1
    chmod 600 "$key"
    openssl pkey -in "$key" "${passin[@]}" -pubout -out "$pub" || return 1
    echo "private key: $key   (keep it offline; back it up; never commit it)"
    echo "public key:  $pub"
    echo "fingerprint: $(signing_fingerprint "$pub")"
    echo "next: scripts/release/signing-keys.sh add-public $pub"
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
    if [[ "$(key_files | while IFS= read -r f; do [[ -n "$f" ]] && signing_fingerprint "$f"; done | sort)" != \
        "$(signing_keyring_fingerprints | sort)" ]]; then
        echo "keyring: the embedded keys differ from security/keys/*.pub (run: signing-keys.sh sync)" >&2
        rc=1
    fi
    if ! diff <(verify_body) <(installer_block) >/dev/null; then
        echo "installer: embedded verifier differs from scripts/lib/release-verify.sh (run: signing-keys.sh sync)" >&2
        rc=1
    fi
    (( rc == 0 )) && echo "keyring ok: $(signing_keyring_fingerprints | wc -l) key(s), installer copy identical"
    return "$rc"
}

case "${1:-}" in
    generate) shift; cmd_generate "$@" ;;
    add-public) shift; cmd_add_public "$@" ;;
    remove) shift; cmd_remove "$@" ;;
    list) cmd_list ;;
    sync) cmd_sync ;;
    check) cmd_check ;;
    -h | --help | "") usage; exit 2 ;;
    *) echo "unknown command: $1" >&2; usage; exit 2 ;;
esac
