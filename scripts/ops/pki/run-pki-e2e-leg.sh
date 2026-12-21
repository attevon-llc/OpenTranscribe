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
#   ./opentr.sh start prod --fresh pki --port-offset <pki block> --with-pki --local-images <tag>
#   RUN_PKI_E2E=true PKI_E2E_URL=https://localhost:<5182 + offset> pytest backend/tests/e2e/test_pki.py -v
#
# ISOLATED (plan 7.6): the stack is the `otfresh-pki` fresh deployment on the `pki` port block of
# scripts/lib/port-blocks.sh, so it never needs the stock names or ports 5173-5183 and runs beside
# the live stack, the rehearsal's stock chain and the other blocks. The fresh machinery moves every
# port it publishes, PKI_HTTPS_PORT and the nginx NGINX_HTTP_PORT / NGINX_HTTPS_PORT included
# (scripts/lib/fresh-prod.sh), and renames every container. `fresh-destroy pki` removes it after.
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

# shellcheck source=scripts/lib/log.sh
source "$SCRIPT_DIR/../../lib/log.sh"

KEEP_STACK=false
LOCAL_IMAGES_TAG="${OT_LOCAL_IMAGES_TAG:-}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --yes)
            # Accepted for the callers: the leg touches only its own fresh deployment now.
            shift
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

# The fresh deployment's name and port block (scripts/lib/port-blocks.sh, the one registry).
# shellcheck source=scripts/lib/port-blocks.sh
source "$REPO_ROOT/scripts/lib/port-blocks.sh"
# shellcheck source=scripts/lib/fresh-stack-claim.sh
source "$REPO_ROOT/scripts/lib/fresh-stack-claim.sh"
PKI_FRESH=pki
PKI_OFFSET="$(port_block_offset pki)" || {
    log_error "no 'pki' port block in scripts/lib/port_blocks.py"; exit $EXIT_MISUSE
}
if ! port_block_probe pki; then
    log_error "the pki port block (+${PKI_OFFSET}) is in use (above); stop what holds it, or ./opentr.sh fresh-destroy ${PKI_FRESH}"
    exit $EXIT_PRECONDITION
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
            log_note "${YELLOW}==>${NC} removing the otfresh-${PKI_FRESH} deployment (release legs are kept)"
            ./opentr.sh fresh-destroy "$PKI_FRESH" --yes >/dev/null 2>&1 || true
            fresh_stack_unclaim "$PKI_FRESH"
        else
            log_note "${YELLOW}==>${NC} --keep-stack: leaving otfresh-${PKI_FRESH} up (remove it with ./opentr.sh fresh-destroy ${PKI_FRESH})"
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

# The stack is a throwaway fresh deployment, so it needs a Flower password, not the operator's: with
# none in the environment or .env, this run generates one (compose's interpolation reads the
# environment; opentr.sh's `source .env` keeps it when .env has no such line). Never printed.
if ! st_require_prestart env:FLOWER_PASSWORD >/dev/null 2>&1; then
    FLOWER_PASSWORD="$(openssl rand -hex 16)" || {
        log_error "openssl could not generate a test FLOWER_PASSWORD"
        exit $EXIT_PRECONDITION
    }
    export FLOWER_PASSWORD
    log_note "${BLUE}==>${NC} FLOWER_PASSWORD is in neither the environment nor .env: the stack gets a generated one"
fi

# What the prod+nginx+PKI overlay needs from the worktree, judged BEFORE a multi-minute image build
# (both are gitignored, so a fresh worktree has neither; E11): compose reads FLOWER_PASSWORD at `up`
# and nginx mounts nginx/ssl.
st_require_prestart env:FLOWER_PASSWORD asset:nginx-ssl || {
    log_error "prod+PKI prerequisites missing (see the FAIL line above)"
    exit $EXIT_PRECONDITION
}

START=(./opentr.sh start prod --fresh "$PKI_FRESH" --port-offset "$PKI_OFFSET" --with-pki)
if [[ -n "$LOCAL_IMAGES_TAG" ]]; then
    START+=(--local-images "$LOCAL_IMAGES_TAG")
    log_note "${BLUE}==>${NC} starting the prod+nginx+PKI stack on the built legs :${LOCAL_IMAGES_TAG} (nothing built)"
else
    START+=(--build)
    log_note "${BLUE}==>${NC} starting the prod+nginx+PKI stack (builds prod images; several minutes)"
fi
STACK_TOUCHED=true
# A pipeline run's `test` stage and stock scenarios read an unclaimed otfresh-* stack from this
# checkout as a rival: claim this one for the run (a no-op outside the pipeline).
fresh_stack_claim "$PKI_FRESH"
if ! "${START[@]}"; then
    log_error "${START[*]} failed"
    rc=$EXIT_GATE
fi

if [[ $rc -eq 0 ]]; then
    # The stack just started must be the one under test: running this checkout's built images and
    # healthy: the fresh deployment's own project, never whichever stack owns the stock ports.
    if ! st_target --fresh "$PKI_FRESH" || ! st_require code=image healthy; then
        log_error "the prod+PKI stack is not this checkout's healthy build (see the FAIL line above)"
        rc=$EXIT_PRECONDITION
    fi
fi

if [[ $rc -eq 0 ]]; then
    # The frontend nginx terminates mTLS on PKI_HTTPS_PORT (deploy/compose/docker-compose.pki.yml default 5182).
    # `opentr.sh start` returned from `up --wait`, which waits for that container's HEALTHCHECK
    # (frontend/Dockerfile.prod), and the same nginx process serves the mTLS listener, so it is
    # answering now: one probe, no poll. A refusal here is a real failure.
    # The block's PKI_HTTPS_PORT, from the registry that applied the offset (never recomputed here).
    PKI_PORT="$(python3 "$REPO_ROOT/scripts/lib/port_blocks.py" ports pki | sed -n 's/^PKI_HTTPS_PORT=//p')"
    if ! curl -sk --max-time 10 "https://localhost:${PKI_PORT}/" >/dev/null 2>&1; then
        log_error "https://localhost:${PKI_PORT} does not answer although the stack reported healthy"
        rc=$EXIT_GATE
    fi
fi

if [[ $rc -eq 0 ]]; then
    log_note "${BLUE}==>${NC} running the PKI e2e suite"
    # RUN_PKI_E2E is the module-level gate on backend/tests/e2e/test_pki.py. Without it the
    # file skips wholesale and the leg would report a pass having run nothing.
    if RUN_PKI_E2E=true PKI_E2E_URL="https://localhost:${PKI_PORT}" "$VENV_PY" -m pytest backend/tests/e2e/test_pki.py -v; then
        log_note "${GREEN}==>${NC} PKI e2e passed"
    else
        log_error "PKI e2e failed"
        rc=$EXIT_GATE
    fi
fi

exit $rc
