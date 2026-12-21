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
# ITS OWN CONFIG (D-073): a prod chain boots hardened, and containers read their secrets only through
# `env_file: .env`, which opentr.sh also sources over the environment, so no export replaces an
# operator's dev value (a weak FLOWER_PASSWORD refused the backend's boot). The stack therefore starts
# from a tree scripts/release-tests/isolated-prod-env.sh prepares under .claude/tmp: a clone of HEAD
# whose .env is .env.example with every secret the hardened startup checks generated fresh, never
# printed, and the test CA and nginx certificate generated inside it. The operator's .env is not
# used, except to name the engine's card on a standalone run (no grant). The tree goes with the stack.
#
# CARD: the pipeline's grant (GPU_DEVICE_ID in this leg's environment), passed as `--gpu-device`;
# without one, the card the operator's .env names for the engine. None at all is exit 3.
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
# Test hook: OT_PKI_PREPARE replaces the isolated-tree script.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
cd "$REPO_ROOT" || exit 2

EXIT_GATE=1
EXIT_MISUSE=2
EXIT_PRECONDITION=3

# shellcheck source=scripts/lib/log.sh
source "$SCRIPT_DIR/../../lib/log.sh"
# shellcheck source=scripts/ops/pki/pki-trust-settle.sh
source "$SCRIPT_DIR/pki-trust-settle.sh"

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
            sed -n '3,46p' "$0"; exit 0
            ;;
        *)
            log_error "unknown option: $1"; exit $EXIT_MISUSE
            ;;
    esac
done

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
PKI_PROJECT="otfresh-${PKI_FRESH}"
PKI_OFFSET="$(port_block_offset pki)" || {
    log_error "no 'pki' port block in scripts/lib/port_blocks.py"; exit $EXIT_MISUSE
}
if ! port_block_probe pki; then
    log_error "the pki port block (+${PKI_OFFSET}) is in use (above); stop what holds it, or ./opentr.sh fresh-destroy ${PKI_FRESH}"
    exit $EXIT_PRECONDITION
fi

# Every run generates new secrets, and a project's named volumes keep the old ones: Postgres would
# reject the new password minutes into the start. Project-scoped by label, never a name grep.
OLD_VOLS="$(docker volume ls -q --filter "label=com.docker.compose.project=${PKI_PROJECT}" 2>/dev/null)" || OLD_VOLS=""
if [[ -n "$OLD_VOLS" ]]; then
    log_error "${PKI_PROJECT} still has volumes holding secrets this run would not know:"
    printf '  %s\n' "$OLD_VOLS" >&2
    log_error "remove them with ./opentr.sh fresh-destroy ${PKI_FRESH} (from the tree it was started in, if kept)"
    exit $EXIT_PRECONDITION
fi

# The engine's card: the pipeline's grant, else the one the operator's .env names (read by name
# through env_reader.py; no other value of that file is used). The main checkout's .env serves a
# worktree, which has none of its own.
CARD="${GPU_DEVICE_ID:-}"
if [[ -z "$CARD" ]]; then
    COMMON_DIR="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
    OPERATOR_ENV="${COMMON_DIR:+${COMMON_DIR%/.git}}"
    OPERATOR_ENV="${OPERATOR_ENV:-$REPO_ROOT}/.env"
    if [[ -f "$OPERATOR_ENV" ]]; then
        CARD="$(python3 "$REPO_ROOT/scripts/lib/env_reader.py" "$OPERATOR_ENV" ENGINE_GPU_DEVICE_ID 2>/dev/null || true)"
        [[ -n "$CARD" ]] || CARD="$(python3 "$REPO_ROOT/scripts/lib/env_reader.py" "$OPERATOR_ENV" GPU_DEVICE_ID 2>/dev/null || true)"
    fi
fi
[[ "$CARD" =~ ^[0-9]+$ ]] || {
    log_error "no GPU card for the engine: run under the pipeline's grant or export GPU_DEVICE_ID=<index>"
    exit $EXIT_PRECONDITION
}

rc=0

# Teardown lives in ONE EXIT trap, armed BEFORE the tree or the stack exists. It used to be the last
# statement of the script, so Ctrl-C/TERM (and any `set -u` abort) between `opentr.sh start`
# and that line left the prod+nginx+PKI stack bound to the stock ports; a failed or
# half-finished `start` is also covered, since containers exist before it returns. INT/TERM are
# converted to an exit so the EXIT trap runs; the 130/143 codes are the shell convention.
# The destroy runs in the tree: the deployment's .fresh/ state is there. Then the tree goes, with
# the generated secrets in its .env.
TREE=""
STACK_TOUCHED=false
teardown_stack() {
    local rc_in=$?
    trap - EXIT INT TERM
    if [[ "$STACK_TOUCHED" == "true" ]]; then
        if [[ "$KEEP_STACK" != "true" ]]; then
            log_note "${YELLOW}==>${NC} removing the ${PKI_PROJECT} deployment (release legs are kept)"
            (cd "$TREE" && ./opentr.sh fresh-destroy "$PKI_FRESH" --yes >/dev/null 2>&1) || true
            fresh_stack_unclaim "$PKI_FRESH"
        else
            log_note "${YELLOW}==>${NC} --keep-stack: leaving ${PKI_PROJECT} up (remove it with: cd ${TREE} && ./opentr.sh fresh-destroy ${PKI_FRESH} --yes, then delete ${TREE})"
        fi
    fi
    if [[ -n "$TREE" && ! ("$STACK_TOUCHED" == "true" && "$KEEP_STACK" == "true") ]]; then
        cd "$REPO_ROOT" && rm -rf -- "$TREE"
    fi
    exit "$rc_in"
}
trap teardown_stack EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

log_note "${BLUE}==>${NC} preparing the isolated prod tree (generated secrets, test CA + client certs)"
PREPARE=("${OT_PKI_PREPARE:-$REPO_ROOT/scripts/release-tests/isolated-prod-env.sh}" prepare pki --name "$PKI_FRESH")
mkdir -p "$REPO_ROOT/.claude/tmp" || exit $EXIT_PRECONDITION
TREE="$(mktemp -d "$REPO_ROOT/.claude/tmp/pki-leg.XXXXXX")" || exit $EXIT_PRECONDITION
PREPARE_OUT="$("${PREPARE[@]}" --dir "$TREE")" || {
    prc=$?
    log_error "could not prepare the isolated prod tree (exit $prc): no stack is started on the operator's .env"
    exit "$prc"
}
[[ "$PREPARE_OUT" == "$TREE" ]] || {
    log_error "the isolated-tree script did not name its tree: '$PREPARE_OUT'"; exit $EXIT_PRECONDITION
}

# The prod+nginx chain this leg tests (fresh-prod.sh loads nginx only with a server name), and the
# granted card for the in-container GPU label; the reservation itself is --gpu-device below.
tree_env() {
    (
        # shellcheck source=scripts/release-tests/lib/env-template.sh
        source "$REPO_ROOT/scripts/release-tests/lib/env-template.sh" && et_set_env "$TREE/.env" "$1" "$2"
    )
}
tree_env NGINX_SERVER_NAME localhost && tree_env GPU_DEVICE_ID "$CARD" || {
    log_error "could not set the tree's .env"; exit $EXIT_PRECONDITION
}

cd "$TREE" || exit $EXIT_PRECONDITION
# The tree's own stack-target: its checks read the tree's .env and assets, never this checkout's.
# shellcheck source=scripts/lib/stack-target.sh
source "$TREE/scripts/lib/stack-target.sh"

# What the prod+nginx+PKI overlay needs, judged BEFORE a multi-minute start: compose reads
# FLOWER_PASSWORD at `up` and nginx mounts nginx/ssl.
st_require_prestart env:FLOWER_PASSWORD asset:nginx-ssl || {
    log_error "prod+PKI prerequisites missing in the prepared tree (see the FAIL line above)"
    exit $EXIT_PRECONDITION
}

START=(./opentr.sh start prod --fresh "$PKI_FRESH" --port-offset "$PKI_OFFSET" --with-pki --gpu-device "$CARD")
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

if [[ $rc -eq 0 ]] && ! pki_settle_trust "$PKI_PROJECT" "${START[@]}"; then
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
    # file skips wholesale and the leg would report a pass having run nothing. The tree's copy of
    # the suite, so it reads the client certs generated there.
    if RUN_PKI_E2E=true PKI_E2E_URL="https://localhost:${PKI_PORT}" "$VENV_PY" -m pytest backend/tests/e2e/test_pki.py -v; then
        log_note "${GREEN}==>${NC} PKI e2e passed"
    else
        log_error "PKI e2e failed"
        rc=$EXIT_GATE
    fi
fi

exit $rc
