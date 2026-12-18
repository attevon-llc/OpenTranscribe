#!/bin/bash
# Shared secret generation: random hex and the engine's internal secret file. Shipped
# (release-manifest.txt, offline package).

[[ -n "${_OT_SECRETS_SH_LOADED:-}" ]] && return 0
_OT_SECRETS_SH_LOADED=1

# ot_random_hex BYTES: BYTES bytes from /dev/urandom as lowercase hex, with no newline. Reads the
# kernel's generator directly, so a host without openssl still gets a secret.
ot_random_hex() {
    head -c "${1:?ot_random_hex needs a byte count}" /dev/urandom | od -An -v -tx1 | tr -d ' \n'
}

# ensure_engine_secret [FILE]: create the engine's internal secret file (compose secret
# ot_engine_internal_secret) when it is missing or empty: 32 random bytes as hex, mode 0600, never
# printed. `docker compose up` fails when the file is absent. FILE defaults to $OT_ENGINE_SECRET_FILE.
ensure_engine_secret() {
    local file="${1:-${OT_ENGINE_SECRET_FILE:?ensure_engine_secret needs a file or OT_ENGINE_SECRET_FILE}}"
    [ -s "$file" ] && return 0
    mkdir -p "$(dirname "$file")"
    (
        umask 077
        ot_random_hex 32 >"$file"
    )
    chmod 600 "$file"
}
