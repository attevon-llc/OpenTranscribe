#!/usr/bin/env bash
# The environment opentr.sh runs in: the worktree .env link, loading .env, the defaults for
# optional variables under set -u, and the build identity (APP_VERSION, GIT_SHA) compose passes to
# the images.
# Sourced by opentr.sh, never run on its own.

# .env is gitignored, so a git worktree (e.g. .claude/worktrees/<name>) does not
# get one automatically -- only the main checkout does. Left alone, every
# *_PASSWORD/*_PORT var compose interpolates comes out empty and the first
# symptom is Postgres crash-looping on "superuser password is not specified" --
# nothing in that output says "you have no .env" (issue #961a).
#
# Auto-link (never copy, never read) the MAIN checkout's .env into this
# worktree when one can be found. `git rev-parse --git-common-dir` resolves to
# the MAIN checkout's .git regardless of which worktree invoked it; comparing
# it against `--git-dir` (this worktree's own, private .git file) is git's own
# documented way to detect "am I a worktree". Only a symlink is created --
# .env's CONTENTS are never opened by this script, per the project's
# secrets-file rule. A RELATIVE symlink is used deliberately: it was confirmed
# to work by hand in a case where an absolute `cp` of the file was refused
# (source-tree permissions), and it keeps working if the whole repo is moved.
# OPENTR_NO_ENV_LINK=1 skips the link: the test suite runs this script from the checkout root
# hundreds of times and must not leave a .env symlink behind in a worktree.
opentr_link_worktree_env() {
    if [ ! -f ".env" ] && [ -z "${OPENTR_NO_ENV_LINK:-}" ]; then
        _ot_common_dir="$(git rev-parse --git-common-dir 2>/dev/null || true)"
        _ot_git_dir="$(git rev-parse --git-dir 2>/dev/null || true)"
        if [ -n "$_ot_common_dir" ] && [ "$_ot_common_dir" != "$_ot_git_dir" ]; then
            _ot_main_root="$(cd "$(dirname "$_ot_common_dir")" && pwd)"
            if [ -f "${_ot_main_root}/.env" ]; then
                _ot_env_rel="$(realpath --relative-to="$PWD" "${_ot_main_root}/.env" 2>/dev/null || echo "${_ot_main_root}/.env")"
                if ln -s "$_ot_env_rel" .env 2>/dev/null; then
                    echo "🔗 No .env in this worktree — linked it from the main checkout (${_ot_env_rel})." >&2
                    echo "   Contents are never read by this script; edit ${_ot_main_root}/.env directly." >&2
                fi
            fi
            unset _ot_main_root _ot_env_rel
        fi
        unset _ot_common_dir _ot_git_dir
    fi
}

# Load environment variables from .env if present
opentr_load_env() {
    if [ -f ".env" ]; then
        snapshot_gpu_device_exports # before .env can overwrite them (warn_ignored_gpu_device_exports)
        set -a
        # .env is the operator's and never in the tree, so ShellCheck cannot follow it (wiki SC1091).
        # shellcheck source=/dev/null
        source ./.env
        set +a
        MODEL_CACHE_DIR="$(resolve_model_cache_dir "$PWD")"
        export MODEL_CACHE_DIR # worktree: main checkout's cache
    fi
}

# Fail loudly, with a specific diagnosis, when a command that actually needs
# .env (i.e. is about to run `docker compose`) finds none -- rather than
# proceeding with every interpolated var empty and letting the first
# container that reads one (historically Postgres) crash-loop on a symptom
# that does not mention .env at all (issue #961a). The auto-link block above
# already resolves the common worktree case; this is what fires when it
# could not (no main checkout found, or the main checkout has no .env either).
require_env_file_or_die() {
    [ -f ".env" ] && return 0

    echo "❌ No .env found in $(pwd)."
    local common_dir git_dir
    common_dir="$(git rev-parse --git-common-dir 2>/dev/null || true)"
    git_dir="$(git rev-parse --git-dir 2>/dev/null || true)"
    if [ -n "$common_dir" ] && [ "$common_dir" != "$git_dir" ]; then
        local main_root
        main_root="$(cd "$(dirname "$common_dir")" && pwd)"
        echo "   This is a git worktree; .env is gitignored so it did not come with it,"
        echo "   and the main checkout (${main_root}) has none either."
        echo "   Create one there, then re-run (this script auto-links it into worktrees):"
        echo "     cp ${main_root}/.env.example ${main_root}/.env"
    else
        echo "   Start from the template:  cp .env.example .env"
    fi
    exit 1
}

# Default the optional .env-sourced variables this script reads — directly or
# through scripts/lib/common.sh — so `set -u` doesn't abort when they're absent from
# .env. These are all genuinely optional (storage paths, nginx server name, GPU
# device id, ports).
#
# Keep this list in sync with what the two files actually expand: backend/tests/unit/tooling/test_shell_env_var_guards.py
# fails the build on any unguarded expansion that is missing here. GPU_DEVICE_ID was the one that got away:
# common.sh tested it bare, so `./opentr.sh start dev` died "unbound variable" on a checkout without a .env.
opentr_default_optional_env() {
    : "${NGINX_SERVER_NAME:=}"
    : "${WITH_ENGINE_SWEEP_FLAG:=}"
    : "${WITH_FAST_DIARIZATION_FLAG:=}"
    : "${MINIO_NAS_PATH:=}"
    : "${POSTGRES_DATA_PATH:=}"
    : "${OPENSEARCH_DATA_PATH:=}"
    : "${COMPOSE_PROFILES:=}"
    # GPU_DEVICE_ID is read by common.sh's benchmark helper via `[ -n "$GPU_DEVICE_ID" ]`,
    # which aborts under `set -u` in any checkout whose .env omits it — i.e. every fresh
    # worktree. Empty means "no specific device", which that helper already handles.
    : "${GPU_DEVICE_ID:=}"
    # --with-pki host ports (deploy/compose/docker-compose.pki.yml / deploy/compose/dev/docker-compose.pki-dev.yml).
    # Both are guarded with `:-` at every read site; listed per this block's contract.
    : "${PKI_HTTPS_PORT:=}"
    : "${PKI_HTTP_PORT:=}"
    : "${OT_PORT_PROBE:=}" # fresh_port_in_use test hook (#1367)
    # Grace period (seconds) for CUDA-holding services on stop/down/restart (issue #782).
    # scripts/lib/common.sh (sourced above) already assigns this with `${OT_STOP_GRACE_GPU:-30}`,
    # which satisfies `set -u` on its own — this entry exists for the drift-guard contract
    # test_stop_grace_period_wiring.py enforces (opentr.sh's defaults block, common.sh's
    # assignment, and the compose `${OT_STOP_GRACE_GPU:-Ns}` default must all agree on 30).
    : "${OT_STOP_GRACE_GPU:=30}"
    # ENVIRONMENT is assigned only inside opentr.sh's own subcommand functions
    # (`ENVIRONMENT=${1:-dev}`), so any path reaching a common.sh helper without going
    # through start/reset first aborted before it could print anything. `dev` matches the
    # default those functions use, so defaulting here cannot change a real invocation.
    : "${ENVIRONMENT:=dev}"
}

opentr_export_build_identity() {
    # Export APP_VERSION so docker compose can pass it through to containers
    # (used instead of ./VERSION file bind-mount to avoid OCI stub creation in dev mode)
    export APP_VERSION
    APP_VERSION=$(cat VERSION 2>/dev/null || echo "unknown")

    # Export GIT_SHA so docker compose can pass it through to containers, same as
    # APP_VERSION above. This is measurement attribution (#55): once a stack is built
    # from baked-in source rather than a bind mount, "which commit is this?" can only
    # be answered from inside the image, so the build has to be told. A dirty working
    # tree is not attributable to a commit either, so it gets a "-dirty" suffix rather
    # than silently reporting the last commit as if it were what's actually running.
    export GIT_SHA
    if git rev-parse --short HEAD >/dev/null 2>&1; then
        GIT_SHA=$(git rev-parse --short HEAD)
        if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
            GIT_SHA="${GIT_SHA}-dirty"
        fi
    else
        GIT_SHA="unknown"
    fi
}
