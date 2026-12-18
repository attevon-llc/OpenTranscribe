#!/bin/bash
# The failure exit shared by the stack smoke scripts: one JSON verdict with --json, else a line on stderr.
#
# Dev/CI only. The caller sets JSON=1 when it was run with --json.

[[ -n "${_OT_SMOKE_VERDICT_SH_LOADED:-}" ]] && return 0
_OT_SMOKE_VERDICT_SH_LOADED=1

# smoke_die REASON [EXIT_CODE]: report the failure and exit (default 1).
smoke_die() {
    if [[ ${JSON:-0} -eq 1 ]]; then
        printf '{"status":"fail","reason":%s}\n' "$(printf '%s' "$1" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')"
    else
        echo "❌ $1" >&2
    fi
    exit "${2:-1}"
}
