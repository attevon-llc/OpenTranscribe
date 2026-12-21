#!/usr/bin/env bash
# docs-screenshots.sh: refresh the docs-site screenshots and the workflow GIF from a throwaway
# --fresh stack seeded with the demo bundle, then destroy the stack.
#
# One run: start `--fresh docs` with the mock LLM through ./opentr.sh, seed the bundle, capture the
# requirement groups of docs-site/static/img/screenshots/shots.toml (capture-group.sh, which runs
# each group's setup script around capture.py), assemble the GIF (capture-gif.sh) and tear the
# stack down with `./opentr.sh fresh-destroy docs --yes --keep-images`. It never touches the live
# stack: the project name is always otfresh-<name>, and an existing one is refused.
#
# Usage: scripts/dev/docs-screenshots.sh --bundle DIR [options]
#   --bundle DIR       the built demo seed bundle (or env DOCS_SEED_BUNDLE); how to build one:
#                      docs-site/docs/operations/public-demo-seed-bundle.md
#   --bundle-id ID     provenance label for the bundle (env DOCS_SEED_BUNDLE_ID; default: the
#                      bundle folder's name)
#   --groups LIST      comma list of manifest groups, default none,llm (none llm watch mic grafana
#                      share; grafana also starts the stack with --with-monitoring)
#   --only IDS         comma list of shot ids, passed to capture.py
#   --name NAME        --fresh deployment name (env DOCS_FRESH_NAME, default docs)
#   --port-offset N    host-port offset for the stack (default 400)
#   --no-gif           skip the workflow GIF
#   --keep-stack       leave the stack up afterwards (diagnosis); destroy it yourself
#   --dry-run          print every command and run none of them
#   -h, --help         this text
# Environment: DOCS_SEED_BUNDLE, DOCS_SEED_BUNDLE_ID, DOCS_FRESH_NAME, E2E_ADMIN_EMAIL and
# E2E_ADMIN_PASSWORD (the fresh stack's admin; dev defaults; never printed), DOCS_PYTHON
# (default backend/venv/bin/python).
# Needs: docker, ffmpeg (GIF), Playwright's Chromium for DOCS_PYTHON, and a checkout whose
# docs-site/static/img/screenshots/ you want rewritten. Run it with no other stack work in flight.
# Exit: 0 done, 1 a step failed, 2 usage error or missing input.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/lib/log.sh
source "$ROOT/scripts/lib/log.sh"
export OT_LOG_TAG=docs-screenshots

OPENTR="${DOCS_OPENTR:-$ROOT/opentr.sh}"
SKILL_SCRIPTS="${DOCS_SKILL_SCRIPTS:-$ROOT/.claude/skills/docs-screenshots/scripts}"
PY="${DOCS_PYTHON:-$ROOT/backend/venv/bin/python}"
SHOTS_DIR="$ROOT/docs-site/static/img/screenshots"

bundle="${DOCS_SEED_BUNDLE:-}"
bundle_id="${DOCS_SEED_BUNDLE_ID:-}"
fresh_name="${DOCS_FRESH_NAME:-docs}"
groups="none,llm"
only=""
port_offset=400
make_gif=1
keep_stack=0
DRY=0

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }
usage_error() {
    echo "docs-screenshots: $1 (see --help)" >&2
    exit 2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --bundle | --bundle-id | --groups | --only | --name | --port-offset)
            [[ $# -ge 2 ]] || usage_error "$1 needs a value"
            case "$1" in
                --bundle) bundle=$2 ;;
                --bundle-id) bundle_id=$2 ;;
                --groups) groups=$2 ;;
                --only) only=$2 ;;
                --name) fresh_name=$2 ;;
                --port-offset) port_offset=$2 ;;
            esac
            shift 2
            ;;
        --no-gif) make_gif=0 && shift ;;
        --keep-stack) keep_stack=1 && shift ;;
        --dry-run) DRY=1 && shift ;;
        -h | --help) usage && exit 0 ;;
        *) usage_error "unknown argument: $1" ;;
    esac
done

[[ "$fresh_name" =~ ^[a-z0-9][a-z0-9-]*$ ]] || usage_error "--name must be lowercase letters, digits and dashes"
[[ "$port_offset" =~ ^[0-9]+$ ]] || usage_error "--port-offset must be a number"
for g in ${groups//,/ }; do
    case "$g" in none | llm | watch | mic | grafana | share) ;; *) usage_error "unknown group '$g' (none llm watch mic grafana share)" ;; esac
done
if [[ -z "$bundle" ]]; then
    [[ "$DRY" == 1 ]] && bundle='<demo bundle dir>' || usage_error "no seed bundle: pass --bundle DIR or set DOCS_SEED_BUNDLE"
fi
[[ -n "$bundle_id" ]] || bundle_id="$(basename "$bundle")"

PROJECT="otfresh-${fresh_name}"
started=0
BACKEND_CTR=""
APP_URL_RESOLVED=""

# run <cmd...>: print the command (dry run) or execute it.
run() {
    if [[ "$DRY" == 1 ]]; then
        printf '+'
        printf ' %q' "$@"
        echo
    else
        "$@"
    fi
}

service_container() {
    docker ps -q --filter "label=com.docker.compose.project=$PROJECT" \
        --filter "label=com.docker.compose.service=$1" | head -n 1
}

preflight() {
    [[ -x "$OPENTR" ]] || die "launcher not found or not executable: $OPENTR"
    [[ -x "$SKILL_SCRIPTS/capture-group.sh" ]] || die "capture-group.sh missing under $SKILL_SCRIPTS"
    command -v docker >/dev/null 2>&1 || die "docker is not on PATH"
    [[ -d "$bundle" ]] || die "seed bundle not found: $bundle (a built demo bundle folder; see public-demo-seed-bundle.md)" 2
    [[ -x "$PY" ]] || die "python not found: $PY (the repo venv: backend/venv; see CLAUDE.md, Backend / venv)"
    if [[ "$make_gif" == 1 ]]; then command -v ffmpeg >/dev/null 2>&1 || die "ffmpeg is not on PATH (needed for the GIF; --no-gif skips it)"; fi
    [[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")" ]] ||
        die "compose project $PROJECT already exists; refusing to reuse or destroy it. Inspect it, then ./opentr.sh fresh-destroy $fresh_name --yes --keep-images"
}

# Always runs on exit: the stack is destroyed only if this run started it.
teardown() {
    local rc=$?
    trap - EXIT
    if [[ "$started" == 1 && "$keep_stack" == 0 ]]; then
        print_info "destroying the capture stack $PROJECT"
        run "$OPENTR" fresh-destroy "$fresh_name" --yes --keep-images ||
            print_warning "fresh-destroy failed; remove it by hand: ./opentr.sh fresh-destroy $fresh_name --yes --keep-images"
    elif [[ "$started" == 1 ]]; then
        print_warning "--keep-stack: $PROJECT is still up; remove it with ./opentr.sh fresh-destroy $fresh_name --yes --keep-images"
    fi
    exit "$rc"
}

start_stack() {
    local flags=(--with-mock-llm)
    [[ ",$groups," == *,grafana,* ]] && flags+=(--with-monitoring)
    print_info "starting $PROJECT (port offset $port_offset) with the mock LLM"
    started=1
    run "$OPENTR" start dev --fresh "$fresh_name" --port-offset "$port_offset" "${flags[@]}" ||
        die "the capture stack did not start; read ./opentr.sh logs backend for the project $PROJECT"
}

resolve_app_url() {
    if [[ "$DRY" == 1 ]]; then
        APP_URL_RESOLVED='http://localhost:<frontend port>'
        echo "+ docker port <frontend container of $PROJECT> 5173/tcp   # APP_URL"
        return
    fi
    local ctr hostport tries=0
    ctr="$(service_container frontend)"
    [[ -n "$ctr" ]] || die "no running frontend in $PROJECT after start"
    hostport="$(docker port "$ctr" 5173/tcp | head -n 1)" || die "the frontend port is not published"
    APP_URL_RESOLVED="http://localhost:${hostport##*:}"
    until curl -fsS --max-time 5 -o /dev/null "$APP_URL_RESOLVED/"; do
        tries=$((tries + 1))
        [[ "$tries" -lt 60 ]] || die "$APP_URL_RESOLVED did not answer within 5 minutes"
        sleep 5
    done
}

seed_bundle() {
    print_info "seeding the demo bundle $bundle_id"
    if [[ "$DRY" == 1 ]]; then
        BACKEND_CTR='<backend container>'
        echo "+ docker ps -q --filter label=com.docker.compose.project=$PROJECT --filter label=com.docker.compose.service=backend"
    else
        BACKEND_CTR="$(service_container backend)"
        [[ -n "$BACKEND_CTR" ]] || die "no running backend in $PROJECT; cannot seed"
    fi
    run docker cp "$bundle" "$BACKEND_CTR:/tmp/ot-demo-bundle"
    run docker exec "$BACKEND_CTR" python -m app.scripts.demo_seed validate --bundle /tmp/ot-demo-bundle ||
        die "the bundle failed validation; rebuild it (public-demo-seed-bundle.md)"
    # The password is passed by name, so it never appears on a command line.
    DEMO_USER_PASSWORD="${E2E_ADMIN_PASSWORD:-password}" run docker exec \
        -e DEMO_MODE=false -e "DEMO_USER_EMAIL=${E2E_ADMIN_EMAIL:-admin@example.com}" -e DEMO_USER_PASSWORD \
        "$BACKEND_CTR" python -m app.scripts.demo_seed import --bundle /tmp/ot-demo-bundle --if-empty ||
        die "the bundle import failed"
}

capture_groups() {
    local commit g extra=()
    commit="$(git -C "$ROOT" rev-parse --short HEAD)"
    [[ -n "$only" ]] && extra+=(--only "$only")
    export APP_URL="$APP_URL_RESOLVED" DOCS_FRESH_NAME="$fresh_name" DOCS_PYTHON="$PY"
    for g in ${groups//,/ }; do
        print_info "capturing group $g"
        run "$SKILL_SCRIPTS/capture-group.sh" "$g" --seed-bundle "$bundle_id" --commit "$commit" \
            --stack "$fresh_name" ${extra[@]+"${extra[@]}"} ||
            die "group $g failed; shots written so far are kept, and --keep-stack leaves the stack up to look at"
    done
    build_gif "$commit"
}

build_gif() {
    [[ "$make_gif" == 1 && ",$groups," == *,none,* && -z "$only" ]] || return 0
    print_info "assembling the workflow GIF from the captured scenes"
    run "$SKILL_SCRIPTS/capture-gif.sh" \
        "$SHOTS_DIR/gallery/gallery-overview.png:2.0" \
        "$SHOTS_DIR/upload/upload-add-media-file.png:1.6" \
        "$SHOTS_DIR/info/notifications-panel.png:1.6" || die "the GIF could not be assembled"
    run "$PY" "$SKILL_SCRIPTS/capture.py" --stamp ../opentranscribe-workflow.gif --shot-id hero-workflow \
        --pages 'README.md;docs-site/src/pages/index.tsx' --seed-bundle "$bundle_id" --commit "$1" \
        --stack "$fresh_name" || die "the GIF provenance row could not be written"
}

main() {
    cd "$ROOT"
    [[ "$DRY" == 1 ]] || preflight
    trap teardown EXIT
    start_stack
    resolve_app_url
    seed_bundle
    capture_groups
    print_success "done: review the changes under docs-site/static/img/screenshots/ with git status"
}

main
