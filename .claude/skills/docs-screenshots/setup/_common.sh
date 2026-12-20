#!/usr/bin/env bash
# Shared helpers for the docs-screenshots setup scripts; sourced, never run on its own.
# The caller sets GROUP before sourcing and defines setup() and undo(), then calls main "$@".

# Shared contract (every setup script here): --undo reverses the setup, --dry-run prints the setup
# and undo commands and runs nothing. Only a --fresh capture stack is touched, never the live one.
# Environment: DOCS_FRESH_NAME (the --fresh name, default docs), E2E_ADMIN_EMAIL and
# E2E_ADMIN_PASSWORD (the capture stack's admin; dev defaults), API_URL (default: the backend's
# published port, read from docker). Secrets are read from the environment, never printed.
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)
# shellcheck source=scripts/lib/log.sh
source "$ROOT/scripts/lib/log.sh"
export OT_LOG_TAG=$GROUP
FRESH_NAME=${DOCS_FRESH_NAME:-docs}
PROJECT="otfresh-${FRESH_NAME}"
STATE_DIR="$ROOT/.claude/tmp/docs-screenshots/$PROJECT"
STATE="$STATE_DIR/$GROUP.state"
MODE=setup
DRY=0
for arg in "$@"; do
    case "$arg" in
        --undo) MODE=undo ;;
        --dry-run) DRY=1 ;;
        -h | --help) sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//' && exit 0 ;;
        *) echo "unknown argument: $arg" >&2 && exit 2 ;;
    esac
done
[ "$DRY" = 1 ] && exec 2>&1

say() { echo "# $*"; }

# run <cmd...>: print the command (dry run) or execute it.
run() {
    if [ "$DRY" = 1 ]; then
        printf '+'
        printf ' %q' "$@"
        echo
    else "$@"; fi
}

# jget <key>: read one key from JSON on stdin (a list or {"items": [...]} yields every uuid).
jget() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(d[sys.argv[1]])' "$1"; }

# service_container <service>: the running container of a service in the capture project.
service_container() {
    docker ps -q --filter "label=com.docker.compose.project=$PROJECT" \
        --filter "label=com.docker.compose.service=$1" | head -n 1
}

# require_fresh_stack: the project name must be a --fresh capture stack that is up.
require_fresh_stack() {
    case "$PROJECT" in otfresh-?*) ;; *) die "refusing: $PROJECT is not a --fresh capture stack" ;; esac
    if [ "$DRY" = 1 ]; then
        echo "+ docker ps -q --filter label=com.docker.compose.project=$PROJECT (must be a --fresh stack, running)"
        return
    fi
    [ -n "$(service_container backend)" ] || die "no running backend in compose project $PROJECT; start it with ./opentr.sh start dev --fresh $FRESH_NAME [--with-mock-llm|--with-monitoring]"
}

# api_login: set API and TOKEN for the capture stack's admin.
api_login() {
    if [ "$DRY" = 1 ]; then
        API="\$API_URL"
        TOKEN='<admin token>'
        echo "+ POST \$API_URL/auth/token (admin from E2E_ADMIN_EMAIL / E2E_ADMIN_PASSWORD, not printed)"
        return
    fi
    if [ -z "${API_URL:-}" ]; then
        local hostport
        hostport=$(docker port "$(service_container backend)" 8080/tcp | head -n 1) || die "backend port not published"
        API_URL="http://127.0.0.1:${hostport##*:}/api"
    fi
    API=$API_URL
    TOKEN=$(
        python3 -c 'import os,urllib.parse as u; print(u.urlencode({"username": os.environ.get("E2E_ADMIN_EMAIL", "admin@example.com"), "password": os.environ.get("E2E_ADMIN_PASSWORD", "password")}))' |
            curl -fsS --max-time 30 -X POST --data @- "$API/auth/token" | jget access_token
    )
}

# api <METHOD> <path> [json-body]: call the capture stack's API as the admin; prints the response.
api() {
    local method=$1 path=$2 body=${3:-}
    if [ "$DRY" = 1 ]; then
        echo "+ $method \$API_URL$path ${body}" >&2
        echo '{"uuid": "<uuid>", "id": "<uuid>"}'
        return
    fi
    local args=(-fsS --max-time 60 -X "$method" -H @- -H 'Content-Type: application/json')
    # The body goes through a process substitution, never argv, so a secret in it stays off `ps`.
    if [ -n "$body" ]; then
        printf 'Authorization: Bearer %s\n' "$TOKEN" | curl "${args[@]}" --data @<(printf %s "$body") "$API$path"
    else
        printf 'Authorization: Bearer %s\n' "$TOKEN" | curl "${args[@]}" "$API$path"
    fi
}

state_add() { [ "$DRY" = 1 ] || { mkdir -p "$STATE_DIR" && echo "$1" >>"$STATE"; }; }
# state_lines <kind>: the recorded values of one kind (dry run: a placeholder).
state_lines() {
    if [ "$DRY" = 1 ]; then
        echo "<$1-recorded-at-setup>"; return
    fi
    if [ -f "$STATE" ]; then sed -n "s/^$1=//p" "$STATE"; fi
}
state_clear() { [ "$DRY" = 1 ] || rm -f "$STATE"; }

# main: --dry-run prints both lists; otherwise run the selected mode only.
main() {
    if [ "$DRY" = 1 ]; then
        say "$GROUP setup"
        setup
        say "$GROUP undo (--undo)"
        undo
    elif [ "$MODE" = undo ]; then
        undo
    else setup; fi
}
