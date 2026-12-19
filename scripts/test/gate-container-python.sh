#!/bin/bash
#
# Drop-in for backend/venv/bin/python that runs the given python argv INSIDE the gate's test
# image, so a gate phase written as `"$PYTEST_PY" -m pytest ...` runs on the Python, packages,
# ffmpeg and model caches that ship instead of on the host venv.
#
#   scripts/test/gate-container-python.sh -m pytest tests/unit -q          # runs in the container
#   scripts/test/gate-container-python.sh --dry-run -m pytest tests/ -q    # print the docker argv, exit 4
#
# Configured ONLY through OT_GC_* variables, which scripts/lib/gate-container.sh (gc_setup)
# exports after it has resolved the stack's image and built the test image once:
#   OT_GC_IMAGE            test image tag (opentranscribe-backend-test:gate-...)
#   OT_GC_ROOT             the checkout under test, mounted at the SAME path
#   OT_GC_MODEL_CACHE_DIR  MODEL_CACHE_DIR; its subdirs mount where the workers mount them
#   OT_GC_GIT_COMMON_DIR   shared git dir of a worktree (same path), so `git` works in tests
#   OT_GC_DOCKER_GID       group of /var/run/docker.sock, for the tests that drive docker
#   OT_GC_EXTRA_MOUNTS     ':'-separated extra same-path dirs (a GATE_ARTIFACT_DIR elsewhere)
#   OT_SPEAKER_BANK_ROOT   the speaker bank, when outside the checkout (else the main checkout's)
#   OT_GC_GPU              set per phase, ONLY on GPU phases: device ids for `--gpus`. Never 0.
#
# Why each docker flag (scripts/notes/dev-test-gate.md has the long form):
#   --network host   conftest pins POSTGRES_HOST=localhost and probes the stack's PUBLISHED
#                    ports, and suites start throwaway containers and reach their published
#                    ports on localhost. Host networking keeps every address identical to host
#                    mode; joining the compose network would break both.
#   --pid host       testrun-registry liveness and the tests that read `ps` / nvidia-smi
#                    process lists see host pids, as the host sweeps that judge them do.
#   same-path mounts tmp paths and checkout paths a test hands to `docker run -v` resolve on
#                    the host daemon to the same files (docker-out-of-docker).
#   --mount          not -v: a missing bind source is an ERROR, never a root-owned empty stub.
#   -e NAME          the host environment is forwarded by NAME, so values (passwords) never
#                    appear in argv, `ps` or --dry-run output.
#   --name           otgate-<project>-<phase>-<pid>. The image carries NO compose labels
#                    (gc_build blanks the ones compose stamped on the base), so a gate container
#                    is never counted as a member of the stack it tests.
set -euo pipefail

DRY_RUN=false
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=true
    shift
fi

for v in OT_GC_IMAGE OT_GC_ROOT OT_GC_MODEL_CACHE_DIR; do
    if [[ -z "${!v:-}" ]]; then
        echo "gate-container-python: $v is not set. This shim is configured by" \
            "scripts/lib/gate-container.sh (gc_setup), which run-integration-tests.sh calls." >&2
        exit 2
    fi
done

# Interpreter-, host- and session-level variables. Everything else the gate (or the operator)
# exported reaches the container exactly as it reaches the venv in host mode.
_gc_deny_exact=" PATH HOME USER LOGNAME SHELL PWD OLDPWD SHLVL _ HOSTNAME TMPDIR TMP TEMP
    VIRTUAL_ENV VIRTUAL_ENV_PROMPT PYTHONPATH PYTHONHOME PYTHONSTARTUP PYTHONUSERBASE
    PYTHONEXECUTABLE LD_LIBRARY_PATH LD_PRELOAD CUDA_VISIBLE_DEVICES NVIDIA_VISIBLE_DEVICES
    HF_HOME TORCH_HOME NLTK_DATA SENTENCE_TRANSFORMERS_HOME DOCKER_HOST DOCKER_CONTEXT
    DOCKER_CONFIG DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS SSH_AUTH_SOCK SSH_AGENT_PID
    SSH_CONNECTION SSH_CLIENT SSH_TTY MAIL LS_COLORS LESSOPEN LESSCLOSE LANG LANGUAGE "
_gc_forwardable() {
    local n=$1
    [[ "$n" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || return 1
    # Editor, terminal and agent-session plumbing (some carry tokens): no test reads them.
    case "$n" in
        OT_GC_* | XDG_* | LC_* | BASH_FUNC_* | CONDA_* | PYENV_* | CLAUDE* | VSCODE_* | TMUX* | \
            NVM_* | COPILOT_* | TERM_PROGRAM* | GIT_ASKPASS | GIT_EDITOR) return 1 ;;
    esac
    [[ "$_gc_deny_exact" != *[[:space:]]"$n"[[:space:]]* ]]
}

# shellcheck source=scripts/lib/gate-container.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/gate-container.sh" # gc_valid_gpu

# gc_phase_slug PYTHON_ARGV... -> a short name for the phase: its junit basename, `collect` for a
# collect-only probe, else the first test path's basename.
gc_phase_slug() {
    local a slug="" first=""
    for a in "$@"; do
        case "$a" in
            --junitxml=*)
                slug="${a##*/}"
                slug="${slug%.xml}"
                ;;
            --collect-only) [[ -n "$slug" ]] || slug=collect ;;
            tests/* | tests) [[ -n "$first" ]] || first="${a%/}" ;;
        esac
    done
    [[ -n "$slug" ]] || {
        first="${first##*/}"
        slug="${first%.py}"
    }
    slug="${slug:-pytest}"
    printf '%s\n' "${slug//[^A-Za-z0-9_.-]/-}"
}

root=$OT_GC_ROOT
# A deterministic, recognisable name: `otgate-` never matches an anchored `^<project>-` lookup,
# and the label below is what tooling keys on. The pid keeps two concurrent probes distinct.
_gc_project="${COMPOSE_PROJECT_NAME:-noproject}"
_gc_name="otgate-${_gc_project//[^A-Za-z0-9_.-]/-}-$(gc_phase_slug "$@")-$$"
args=(run --rm --name "$_gc_name" --network host --pid host
    --label org.opentranscribe.gate-pytest=1 -w "$root/backend")

_gc_mount() { args+=(--mount "type=bind,src=$1,dst=$2"); }
_gc_mount "$root" "$root"
# The dev stack mounts ./backend:/app; doing the same makes the image's PYTHONPATH=/app name
# the checkout's code, so a subprocess importing `app` from another cwd gets the code under test.
_gc_mount "$root/backend" /app
_gc_mount /tmp /tmp
if [[ -n "${OT_GC_GIT_COMMON_DIR:-}" && "$OT_GC_GIT_COMMON_DIR" != "$root"/* ]]; then
    _gc_mount "$OT_GC_GIT_COMMON_DIR" "$OT_GC_GIT_COMMON_DIR"
fi
# conftest reads <checkout>/.env for the DB/MinIO credentials. In a worktree that is a symlink to
# the main checkout's .env (opentr.sh links it), which the container does not otherwise see, so it
# dangled and every DB test failed on the password. Mount the target, read-only, at its own path.
if [[ -L "$root/.env" ]] && _gc_env_target="$(realpath -e -- "$root/.env" 2>/dev/null)" &&
    [[ "$_gc_env_target" != "$root"/* ]]; then
    args+=(--mount "type=bind,src=$_gc_env_target,dst=$_gc_env_target,readonly")
fi
# backend/venv in a worktree is the same kind of symlink to the main checkout's venv. Nothing in
# the container runs it (LANE_CHECK_PYTHON / RERUN_PYTHON point the host scripts at the image's
# interpreter, Dockerfile.test), but tests read paths under it: the doc-reference guard checks
# that `backend/venv/bin/activate` exists, and found 25 "stale" references to a dangling link.
if [[ -L "$root/backend/venv" ]] && _gc_venv_target="$(realpath -e -- "$root/backend/venv" 2>/dev/null)" &&
    [[ "$_gc_venv_target" != "$root"/* ]]; then
    args+=(--mount "type=bind,src=$_gc_venv_target,dst=$_gc_venv_target,readonly")
fi
# The engine's internal secret (OT_ENGINE_INTERNAL_SECRET_FILE, set by run-integration-tests.sh
# for the phases that call the engine) lives under the stack's own checkout or .fresh/<name>/,
# often outside this one. Mount it read-only at its own path; only the path is ever in argv.
if [[ -n "${OT_ENGINE_INTERNAL_SECRET_FILE:-}" && -f "$OT_ENGINE_INTERNAL_SECRET_FILE" &&
    "$OT_ENGINE_INTERNAL_SECRET_FILE" != "$root"/* ]]; then
    args+=(--mount "type=bind,src=$OT_ENGINE_INTERNAL_SECRET_FILE,dst=$OT_ENGINE_INTERNAL_SECRET_FILE,readonly")
fi
# The engine's test ffmpeg (lavfi device; scripts/engine/engine-test-ffmpeg.sh) is an install tree
# <key>/{bin,lib}: mount the tree read-only at its own path. Tests put its lib/ on the child's
# LD_LIBRARY_PATH themselves (tests/fixtures/lavfi_ffmpeg.py), never this container's.
if [[ -n "${OT_ENGINE_TEST_FFMPEG:-}" && -x "$OT_ENGINE_TEST_FFMPEG" ]]; then
    _gc_ffmpeg_tree="$(dirname "$(dirname "$OT_ENGINE_TEST_FFMPEG")")"
    [[ "$_gc_ffmpeg_tree" == "$root"/* ]] ||
        args+=(--mount "type=bind,src=$_gc_ffmpeg_tree,dst=$_gc_ffmpeg_tree,readonly")
fi
# The pinned speaker bank is git-ignored data in the MAIN checkout's benchmark/ (or wherever
# OT_SPEAKER_BANK_ROOT names): a gate run from a worktree reads it by that absolute path, which
# the container does not otherwise see. Read-only; an absent bank is not mounted, so the tests that
# need it fail on a missing path instead of reading an empty root-owned stub.
_gc_bank="${OT_SPEAKER_BANK_ROOT:-}"
if [[ -z "$_gc_bank" && -n "${OT_GC_GIT_COMMON_DIR:-}" ]]; then
    _gc_bank="$(dirname "$OT_GC_GIT_COMMON_DIR")/benchmark/speaker_bank"
fi
if [[ -n "$_gc_bank" && -d "$_gc_bank" && "$_gc_bank" != "$root"/* ]]; then
    args+=(--mount "type=bind,src=$_gc_bank,dst=$_gc_bank,readonly")
fi
# One shared bytecode cache. The image sets PYTHONDONTWRITEBYTECODE=1, which also stops pytest
# caching its assertion-rewritten test modules, so every gate pytest process recompiled app/ and
# every test file. PYTHONPYCACHEPREFIX keeps the .pyc files out of the tree and, anchored in the
# MAIN checkout, shares them across worktrees (docs.python.org/3/using/cmdline.html).
_gc_main="$root"
[[ -n "${OT_GC_GIT_COMMON_DIR:-}" ]] && _gc_main="$(dirname "$OT_GC_GIT_COMMON_DIR")"
_gc_pycache="$_gc_main/.claude/tmp/gate-pycache"
mkdir -p -- "$_gc_pycache"
[[ "$_gc_pycache" == "$root"/* ]] || _gc_mount "$_gc_pycache" "$_gc_pycache"
if [[ -n "${OT_GC_EXTRA_MOUNTS:-}" ]]; then
    IFS=: read -r -a _gc_extra <<<"$OT_GC_EXTRA_MOUNTS"
    for d in "${_gc_extra[@]}"; do
        [[ -n "$d" ]] && _gc_mount "$d" "$d"
    done
fi
# Same targets as the workers in docker-compose.yml.
mcd=$OT_GC_MODEL_CACHE_DIR
for sub in huggingface nltk_data; do
    [[ -d "$mcd/$sub" ]] && _gc_mount "$mcd/$sub" "/home/appuser/.cache/$sub"
done
if [[ -S /var/run/docker.sock ]]; then
    _gc_mount /var/run/docker.sock /var/run/docker.sock
    [[ -n "${OT_GC_DOCKER_GID:-}" ]] && args+=(--group-add "$OT_GC_DOCKER_GID")
fi

if [[ -n "${OT_GC_GPU:-}" ]]; then
    if ! gc_valid_gpu "$OT_GC_GPU"; then
        echo "gate-container-python: refusing OT_GC_GPU='$OT_GC_GPU' (device ordinals only," \
            "and never GPU 0: root CLAUDE.md reserves it for unrelated work)" >&2
        exit 2
    fi
    args+=(--gpus "\"device=$OT_GC_GPU\"")
else
    # Inert under runc (this host's default runtime); under a daemon whose DEFAULT runtime is
    # nvidia it is what keeps a non-GPU phase from seeing every card (NVIDIA Container Toolkit:
    # NVIDIA_VISIBLE_DEVICES=void behaves like runc).
    args+=(-e NVIDIA_VISIBLE_DEVICES=void)
fi

# The lane gate runs its throwaway-container lane at `nice -n 10`; niceness does not cross into
# a container, so carry it over as the documented CPU weight (default 1024).
_gc_nice=$(nice)
if ((_gc_nice > 0)); then
    args+=(--cpu-shares "$((1024 * (20 - _gc_nice) / 20))")
fi

while IFS= read -r name; do
    _gc_forwardable "$name" && args+=(-e "$name")
done < <(compgen -e | sort -u)

# After the forwarding loop: docker applies -e in order, so these beat a forwarded host value. An
# empty PYTHONDONTWRITEBYTECODE counts as unset to Python.
args+=(-e PYTHONDONTWRITEBYTECODE= -e "PYTHONPYCACHEPREFIX=$_gc_pycache")

args+=("$OT_GC_IMAGE" python "$@")

if $DRY_RUN; then
    printf 'docker'
    printf ' %q' "${args[@]}"
    printf '\n'
    # 4 = NOT MEASURED: a dry run must never read as a pass in any gate phase.
    exit 4
fi
exec docker "${args[@]}"
