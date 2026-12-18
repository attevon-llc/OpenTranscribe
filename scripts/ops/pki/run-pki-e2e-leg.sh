#!/bin/bash
# shellcheck disable=SC2329 # the cleanup function is installed with `trap` and ShellCheck 0.12 reports a trap handler as never invoked when the script also calls `exit` (inventory/shell.md F6)
#
# scripts/ops/pki/run-pki-e2e-leg.sh — the PKI/mTLS leg of the full test matrix (leg `3-pki`),
# executed end to end.
#
# It exists so scripts/test/test-matrix.sh can RUN that leg instead of printing it. The matrix
# dispatcher owns no test logic by design, and this leg is the one that needs real
# orchestration: three commands from full-test-matrix.md's "PKI/mTLS is prod+nginx ONLY"
# section, around a stack that is neither the dev stack nor a release-test stack.
#
#   ./scripts/ops/pki/setup-test-pki.sh
#   ./opentr.sh start prod --with-pki --local-images <tag>    (or --build without a tag)
#   RUN_PKI_E2E=true pytest backend/tests/e2e/test_pki.py -v
#
# IMAGES: with `--local-images <tag>` (or OT_LOCAL_IMAGES_TAG) the leg runs the legs
# `release.sh build <tag>` already made and builds nothing (owner rule: build once, every check
# against those images; scripts/lib/image-source.sh). Without a tag it builds prod images itself,
# for a standalone run.
#
# WHY PROD: Vite cannot terminate mTLS, so there is no dev-mode PKI variant and none should
# be invented (that sentence is in the doc verbatim). nginx does the client-cert termination,
# which only the prod+nginx+pki overlay chain provides.
#
# Exit codes — the STANDARD contract shared with scripts/release/release.sh and scripts/test/test-matrix.sh:
#   0 pass · 1 gate failed · 2 misuse · 3 precondition unmet · 4 operator abort
#
# Usage: scripts/ops/pki/run-pki-e2e-leg.sh [--yes] [--keep-stack] [--local-images <tag>]

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
cd "$REPO_ROOT" || exit 2

EXIT_GATE=1
EXIT_MISUSE=2
EXIT_PRECONDITION=3
EXIT_ABORT=4

# shellcheck source=scripts/lib/log.sh
source "$SCRIPT_DIR/../../lib/log.sh"

ASSUME_YES=false
KEEP_STACK=false
LOCAL_IMAGES_TAG="${OT_LOCAL_IMAGES_TAG:-}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --yes)
            ASSUME_YES=true; shift
            ;;
        --keep-stack)
            KEEP_STACK=true; shift
            ;;
        --local-images)
            [[ $# -ge 2 && "${2#-}" == "$2" ]] || {
                log_error "--local-images needs an image tag (e.g. v0.8.0)"; exit $EXIT_MISUSE
            }
            LOCAL_IMAGES_TAG="$2"; shift 2
            ;;
        -h | --help)
            sed -n '3,28p' "$0"; exit 0
            ;;
        *)
            log_error "unknown option: $1"; exit $EXIT_MISUSE
            ;;
    esac
done

# shellcheck source=scripts/lib/stack-target.sh
source "$REPO_ROOT/scripts/lib/stack-target.sh"

VENV_PY="$REPO_ROOT/backend/venv/bin/python"
[[ -x "$VENV_PY" ]] || {
    log_error "backend/venv is missing — this leg runs pytest from it (see backend/CLAUDE.md)"
    exit $EXIT_PRECONDITION
}

# This leg starts a PROD stack under the stock opentranscribe-* names, so it needs the field
# clear. Any release-test scenario run earlier in the same stage leaves ITS stack up on purpose
# (run standalone, you want to poke at what you just installed), so tear those down first — the
# same reasoning scripts/release/65-rehearse.sh uses to justify tearing Scenario A down before
# Scenario B: these are containers this stage created minutes ago, not an operator's deployment.
#
# `--cleanup` only removes resources carrying the com.opentranscribe.release-test label and
# re-checks lib/guardrails.sh's path allowlist before removing anything, so it cannot reach the
# production volumes.
# `grep -c ... -gt 0`, never `| grep -q`. This script runs under `set -uo pipefail`, so a
# `grep -q` that exits at its first match can leave `docker ps` with SIGPIPE (141) and
# `pipefail` reports that as the pipeline's status — a MATCH read as a non-match. All three
# checks in this block would then answer wrong in the same direction: the cleanup is skipped,
# the wait loop breaks early, and the "containers remain" guard passes, so the PKI prod stack
# is started into ports that are still bound. `grep -c` consumes the whole stream.
if [ "$(docker ps -a --format '{{.Names}}' | grep -c '^opentranscribe-')" -gt 0 ]; then
    if [[ "$ASSUME_YES" != "true" ]]; then
        log_error "opentranscribe-* containers exist and --yes was not given; refusing to tear them down"
        log_note "  Inspect them, then re-run with --yes, or clear them yourself:"
        log_note "    ./scripts/release-tests/test-fresh-install.sh --cleanup --yes"
        log_note "    ./scripts/release-tests/test-upgrade.sh --cleanup --yes"
        exit $EXIT_ABORT
    fi
    log_note "${YELLOW}==>${NC} clearing release-test stacks so the PKI prod stack can bind the stock names/ports"
    ./scripts/release-tests/test-fresh-install.sh --cleanup --yes >/dev/null 2>&1 || true
    ./scripts/release-tests/test-upgrade.sh --cleanup --yes >/dev/null 2>&1 || true
    ./scripts/release-tests/test-lite-mode.sh --cleanup --yes >/dev/null 2>&1 || true
    for _ in $(seq 1 30); do
        [ "$(docker ps -a --format '{{.Names}}' | grep -c '^opentranscribe-')" -gt 0 ] || break
        sleep 2
    done
    if [ "$(docker ps -a --format '{{.Names}}' | grep -c '^opentranscribe-')" -gt 0 ]; then
        log_error "opentranscribe-* containers remain after cleanup; the PKI stack cannot start"
        docker ps -a --format '  {{.Names}}\t{{.Status}}' | grep '^  opentranscribe-' >&2
        exit $EXIT_PRECONDITION
    fi
fi

rc=0

# Teardown lives in ONE EXIT trap, armed BEFORE the stack is started. It used to be the last
# statement of the script, so Ctrl-C/TERM (and any `set -u` abort) between `opentr.sh start`
# and that line left the prod+nginx+PKI stack bound to the stock ports; a failed or
# half-finished `start` is also covered, since containers exist before it returns. INT/TERM are
# converted to an exit so the EXIT trap runs; the 130/143 codes are the shell convention.
STACK_TOUCHED=false
teardown_stack() {
    local rc_in=$?
    trap - EXIT INT TERM
    if [[ "$STACK_TOUCHED" == "true" ]]; then
        if [[ "$KEEP_STACK" != "true" ]]; then
            log_note "${YELLOW}==>${NC} stopping the PKI prod stack"
            ./opentr.sh stop >/dev/null 2>&1 || true
        else
            log_note "${YELLOW}==>${NC} --keep-stack: leaving the PKI prod stack up (stop it with ./opentr.sh stop)"
        fi
    fi
    exit "$rc_in"
}
trap teardown_stack EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

log_note "${BLUE}==>${NC} generating the test PKI (CA + client certs)"
if ! ./scripts/ops/pki/setup-test-pki.sh; then
    log_error "setup-test-pki.sh failed — no CA/client certs to authenticate with"
    exit $EXIT_GATE
fi

# What the prod+nginx+PKI overlay needs from the worktree, judged BEFORE a multi-minute image build
# (both are gitignored, so a fresh worktree has neither; E11): compose reads FLOWER_PASSWORD at `up`
# and nginx mounts nginx/ssl.
st_require_prestart env:FLOWER_PASSWORD asset:nginx-ssl || {
    log_error "prod+PKI prerequisites missing (see the FAIL line above)"
    exit $EXIT_PRECONDITION
}

START=(./opentr.sh start prod --with-pki)
if [[ -n "$LOCAL_IMAGES_TAG" ]]; then
    START+=(--local-images "$LOCAL_IMAGES_TAG")
    log_note "${BLUE}==>${NC} starting the prod+nginx+PKI stack on the built legs :${LOCAL_IMAGES_TAG} (nothing built)"
else
    START+=(--build)
    log_note "${BLUE}==>${NC} starting the prod+nginx+PKI stack (builds prod images; several minutes)"
fi
STACK_TOUCHED=true
if ! "${START[@]}"; then
    log_error "${START[*]} failed"
    rc=$EXIT_GATE
fi

if [[ $rc -eq 0 ]]; then
    # The stack just started must be the one under test: running this checkout's built images and
    # healthy. `--stock` resolves the one live project (the field was cleared above).
    if ! st_target --stock || ! st_require code=image healthy; then
        log_error "the prod+PKI stack is not this checkout's healthy build (see the FAIL line above)"
        rc=$EXIT_PRECONDITION
    fi
fi

if [[ $rc -eq 0 ]]; then
    # The frontend nginx terminates mTLS on PKI_HTTPS_PORT (deploy/compose/docker-compose.pki.yml default 5182).
    # `opentr.sh start` returned from `up --wait`, which waits for that container's HEALTHCHECK
    # (frontend/Dockerfile.prod), and the same nginx process serves the mTLS listener, so it is
    # answering now: one probe, no poll. A refusal here is a real failure.
    PKI_PORT="${PKI_HTTPS_PORT:-5182}"
    if ! curl -sk --max-time 10 "https://localhost:${PKI_PORT}/" >/dev/null 2>&1; then
        log_error "https://localhost:${PKI_PORT} does not answer although the stack reported healthy"
        rc=$EXIT_GATE
    fi
fi

if [[ $rc -eq 0 ]]; then
    log_note "${BLUE}==>${NC} running the PKI e2e suite"
    # RUN_PKI_E2E is the module-level gate on backend/tests/e2e/test_pki.py. Without it the
    # file skips wholesale and the leg would report a pass having run nothing.
    if RUN_PKI_E2E=true "$VENV_PY" -m pytest backend/tests/e2e/test_pki.py -v; then
        log_note "${GREEN}==>${NC} PKI e2e passed"
    else
        log_error "PKI e2e failed"
        rc=$EXIT_GATE
    fi
fi

exit $rc
