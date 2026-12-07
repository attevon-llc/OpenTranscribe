#!/bin/bash
# The live-session token key (issue #69, docs/design/v080_opt_wave4_plan.md section 3.3).
#
# The API signs live tokens with an Ed25519 private key; the engine verifies them offline with the
# public half. This creates the pair once and prints the key id (`kid`):
#
#   <key file>                            private PEM, mode 0600, mounted into the API container only
#   <dir of key file>/live-keys/<kid>.pub.pem
#                                         public PEM, mode 0644, mounted read-only into the engine
#
# `kid` is the first 16 hex characters of the SHA-256 of the public key's DER SubjectPublicKeyInfo
# (the same value `app/services/live/tokens.py` puts in the token header).
#
# Idempotent: an existing private key is kept, its public file is re-created if missing, and the
# same `kid` is printed every time. Rotation, by hand: move the private key away, run this again
# (a new pair and a new `kid`), restart the API, and delete the old public file after 5 minutes.
#
# Sourced by scripts/lib/engine-overlay.sh (every `./opentr.sh start`/`reset`/`rebuild`), or run:
#   scripts/lib/live_keys.sh ensure [<key file>]       default ./secrets/ot_live_token_key
#
# Tooling: `openssl genpkey -algorithm ed25519`, `openssl pkey` and `openssl dgst` (OpenSSL 1.1.1+;
# https://docs.openssl.org/master/man1/openssl-genpkey/). Nothing secret is ever printed.

LIVE_KEY_FILE_NAME="ot_live_token_key"
LIVE_PUBLIC_DIR_NAME="live-keys"
LIVE_KEY_DEFAULT_FILE="./secrets/$LIVE_KEY_FILE_NAME"

# The kid of the public key in a private PEM.
# Usage: live_keys_kid <private pem>
live_keys_kid() {
    local digest
    digest="$(openssl pkey -in "$1" -pubout -outform DER | openssl dgst -sha256 -r)" || return 1
    printf '%s\n' "${digest:0:16}"
}

# Creates the pair when the private key is missing, repairs a missing public file, prints the kid.
# Usage: live_keys_ensure <private key file>
live_keys_ensure() {
    local key="$1" dir kid pub_dir pub
    dir="$(dirname "$key")"
    pub_dir="$dir/$LIVE_PUBLIC_DIR_NAME"
    command -v openssl >/dev/null 2>&1 || {
        echo "live_keys: openssl is required to create the live token key" >&2
        return 1
    }
    mkdir -p "$dir" "$pub_dir" || {
        echo "live_keys: cannot create $dir (is it owned by root? remove it and run again)" >&2
        return 1
    }
    if [ ! -s "$key" ]; then
        (
            umask 077
            openssl genpkey -algorithm ed25519 -out "$key"
        ) || return 1
        chmod 600 "$key"
    fi
    kid="$(live_keys_kid "$key")" || return 1
    pub="$pub_dir/$kid.pub.pem"
    if [ ! -s "$pub" ]; then
        openssl pkey -in "$key" -pubout -out "$pub" || return 1
        chmod 644 "$pub"
    fi
    chmod 755 "$pub_dir"
    printf '%s\n' "$kid"
}

live_keys_usage() {
    cat <<'EOF'
Usage: live_keys.sh ensure [<key file>]       (default ./secrets/ot_live_token_key)

Creates the Ed25519 key pair that signs and verifies live-session tokens, once.
  <key file>                              private key (0600), for the API container
  <dir of key file>/live-keys/<kid>.pub.pem
                                          public key (0644), for the engine (read-only)
Prints the key id (kid). Running it again changes nothing and prints the same kid.

Options:
  -h, --help    show this help
EOF
}

live_keys_main() {
    case "${1:-}" in
        -h | --help | help)
            live_keys_usage
            ;;
        ensure)
            live_keys_ensure "${2:-$LIVE_KEY_DEFAULT_FILE}"
            ;;
        *)
            live_keys_usage >&2
            return 2
            ;;
    esac
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    set -euo pipefail
    live_keys_main "$@"
fi
