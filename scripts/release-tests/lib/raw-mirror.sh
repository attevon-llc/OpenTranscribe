#!/bin/bash
# A `curl` wrapper for the SOURCE release's own scripts, so Scenario B can run a v0.6.x
# `update-full` against the tree under test.
#
# Why it exists: the 0.6.x manager has the project's raw-content URL written into it
# (https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/<ref>/<path>) and reads no
# override variable. The 0.7.0 manager and installer read OPENTRANSCRIBE_RAW_BASE, so they need
# no shim; this file is for the old script only.
#
# It starts NO server. The caller has already run rls_start (scripts/release/rehearse-local-source.sh),
# which serves `git archive HEAD` over TLS and exports OPENTRANSCRIBE_RAW_BASE and CURL_CA_BUNDLE.
# A request for the project's raw URL is sent to that server (same path after the host); any
# other request goes to the real curl untouched.
#
# The ref segment: the old script asks for <ref> = its pin, or the default branch when the pin is
# unset. The local server holds one ref (the version under test). When OT_RAW_MIRROR_REF is set the
# ref segment is replaced by it, so an unpinned install resolves to the tree under test too. A pin
# set to the version under test needs no replacement.
#
# Sourced by test-upgrade.sh; the wrapper script it writes sources this file again.
#   rm_rewrite_url URL        print URL, rewritten when it is the project's raw URL
#   rm_install_shim DIR       write DIR/curl; 1 when OPENTRANSCRIBE_RAW_BASE is unset
#   rm_run_with_shim DIR CMD  run CMD with DIR first on PATH
#   rm_remove_shim DIR        delete DIR/curl

set -euo pipefail

RM_PROJECT_RAW_PREFIX="${RM_PROJECT_RAW_PREFIX:-https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/}"

rm_rewrite_url() {
    local url="$1" rest ref path
    local base="${OPENTRANSCRIBE_RAW_BASE:-}"
    if [[ -z "$base" || "$url" != "$RM_PROJECT_RAW_PREFIX"* ]]; then
        printf '%s\n' "$url"
        return 0
    fi
    rest="${url#"$RM_PROJECT_RAW_PREFIX"}"
    if [[ -n "${OT_RAW_MIRROR_REF:-}" && "$rest" == */* ]]; then
        ref="${rest%%/*}"
        path="${rest#"$ref"/}"
        rest="${OT_RAW_MIRROR_REF}/${path}"
    fi
    printf '%s/%s\n' "${base%/}" "$rest"
}

# The real curl is looked up once, with DIR taken out of PATH, and written into the wrapper.
rm_install_shim() {
    local dir="$1" real path_without lib
    [[ -n "${OPENTRANSCRIBE_RAW_BASE:-}" ]] || {
        echo "raw-mirror: OPENTRANSCRIBE_RAW_BASE is unset; call rls_start first (this file starts no server)" >&2
        return 1
    }
    path_without=":${PATH}:"
    path_without="${path_without//:${dir}:/:}"
    path_without="${path_without#:}"
    real="$(PATH="${path_without%:}" command -v curl)" || {
        echo "raw-mirror: no curl on PATH" >&2
        return 1
    }
    lib="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/raw-mirror.sh"
    mkdir -p "$dir"
    {
        printf '#!/bin/bash\n'
        printf 'set -euo pipefail\n'
        printf 'source %q\n' "$lib"
        printf 'args=()\n'
        printf 'for a in "$@"; do args+=("$(rm_rewrite_url "$a")"); done\n'
        printf 'exec %q "${args[@]}"\n' "$real"
    } >"$dir/curl"
    chmod +x "$dir/curl"
}

rm_run_with_shim() {
    local dir="$1"
    shift
    PATH="${dir}:${PATH}" "$@"
}

rm_remove_shim() {
    rm -f "$1/curl"
}
