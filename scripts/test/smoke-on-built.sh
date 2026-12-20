#!/bin/bash
#
# Run one of the smoke legs (2b, 2c, 2d, 2e, llm) of the test pipeline on its own fresh stack built from the
# release images: start the stack on the leg's port block, run the existing smoke against it, and
# always destroy the stack afterwards.
#
# Usage:
#   scripts/test/smoke-on-built.sh <2b|2c|2d|2e|llm> <version> [--dry-run]
#   scripts/test/smoke-on-built.sh --help
#
#   2b  GPU scaling smoke     block smoke-b, --gpu-scale on the cards of OT_PIPELINE_GPU_CARDS
#                             (space list; default 1 2; fewer than two distinct cards: exit 4),
#                             scripts/test/gpu-scale-smoke.sh
#   2c  engine readiness      block smoke-c, scripts/engine/engine-smoke.sh
#   2d  lite (CPU-only)       block smoke-d, --lite, scripts/test/lite-smoke.sh; the prod chain,
#                             started from an isolated tree (see below)
#   2e  model matrix          block smoke-e, one card (the first of OT_PIPELINE_GPU_CARDS; default 1):
#                             the smaller Whisper models and Parakeet v2/v3 each transcribe a known
#                             clip inside the card profile's VRAM budget, scripts/test/model-matrix-smoke.sh.
#                             A model not provisioned in the host cache is NOT MEASURED (exit 4,
#                             checked before the stack starts), never a pass
#   llm real-model LLM leg    block llm, --with-llm-test: the engine on the first card of
#                             OT_PIPELINE_GPU_CARDS, the vLLM (LLM_TEST_GPU_DEVICE_ID) on the second,
#                             then the full pipeline smoke (test_full_pipeline_smoke.py)
#
# A prod chain (2d) runs hardened: the backend refuses to boot on a default or missing FLOWER_PASSWORD,
# REDIS_PASSWORD, JWT_SECRET_KEY, ENCRYPTION_KEY or MinIO KMS key (backend/app/core/startup_validation.py),
# and containers read those only through `env_file: .env`, which no shell export overrides. So the start
# runs from an isolated tree (scripts/release-tests/isolated-prod-env.sh prepare lite) whose .env is
# generated with fresh strong secrets, never the operator's .env, never logged; the tree is removed
# after the stack is destroyed.
#
# The fresh name is the block name (scripts/cli/opentr-fresh.sh turns any name into a slug), the
# port offset comes from scripts/lib/port_blocks.py. The destroy keeps the images: the later legs
# of the pipeline need the built ones.
#
# Overrides, for tests only: OT_SMOKE_OPENTR (default ./opentr.sh), OT_SMOKE_E2E (default
# scripts/test/e2e/run-e2e.sh, mode llm), OT_SMOKE_PREPARE (default the isolated-tree script).
#
# Exit codes: the smoke's (0 pass, 1 fail, 4 not measured); 2 for a misuse; the start's code when
# the stack does not come up.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OPENTR="${OT_SMOKE_OPENTR:-./opentr.sh}"

usage() { sed -n '3,41p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

MODE=""
VERSION=""
DRY_RUN=0
for arg in "$@"; do
    case "$arg" in
        --help | -h)
            usage; exit 0
            ;;
        --dry-run) DRY_RUN=1 ;;
        -*)
            echo "unknown option: $arg" >&2; exit 2
            ;;
        *)
            if [[ -z "$MODE" ]]; then
                MODE="$arg"
            elif [[ -z "$VERSION" ]]; then
                VERSION="$arg"
            else
                echo "unexpected argument: $arg" >&2; exit 2
            fi
            ;;
    esac
done
[[ -n "$MODE" && -n "$VERSION" ]] || {
    usage >&2; exit 2
}
# Each engine takes its own card's profile budget (2b runs two cards); an inherited budget is wrong
# on one card class or the other (scripts/lib/gpu_slots.py header).
unset OT_ENGINE__GPU__VRAM_BUDGET_MB

# CARDS without repeats, first occurrence kept (a grant lists a card once per slot).
distinct_cards() {
    local card seen=" " out=()
    for card in "${CARDS[@]}"; do
        [[ "$seen" == *" $card "* ]] && continue
        seen+="$card "
        out+=("$card")
    done
    CARDS=("${out[@]}")
}

START_FLAGS=()
START_ENV=()
START_MODE=dev
case "$MODE" in
    2b)
        BLOCK="smoke-b"
        SMOKE=(scripts/test/gpu-scale-smoke.sh)
        read -r -a CARDS <<<"${OT_PIPELINE_GPU_CARDS-1 2}"
        distinct_cards
        # --gpu-scale on one card starts one engine and passes without testing a second card.
        ((${#CARDS[@]} >= 2)) || {
            echo "mode 2b needs two distinct cards in OT_PIPELINE_GPU_CARDS: not measured" >&2; exit 4
        }
        START_FLAGS=(--gpu-scale)
        START_ENV=("ENGINE_GPU_DEVICE_IDS=$(
            IFS=,
            echo "${CARDS[*]}"
        )")
        ;;
    2c)
        BLOCK="smoke-c"
        SMOKE=(scripts/engine/engine-smoke.sh)
        ;;
    2d)
        BLOCK="smoke-d"
        SMOKE=(scripts/test/lite-smoke.sh)
        # opentr.sh refuses `start dev --lite --local-images`: lite on built images is the prod chain.
        START_MODE=prod
        START_FLAGS=(--lite)
        ;;
    2e)
        BLOCK="smoke-e"
        SMOKE=(scripts/test/model-matrix-smoke.sh)
        read -r -a CARDS <<<"${OT_PIPELINE_GPU_CARDS-1}"
        distinct_cards
        ((${#CARDS[@]} >= 1)) || {
            echo "mode 2e needs one card in OT_PIPELINE_GPU_CARDS: not measured" >&2; exit 4
        }
        # The engine takes its card's own profile budget (header of scripts/lib/gpu_slots.py).
        START_ENV=("ENGINE_GPU_DEVICE_ID=${CARDS[0]}")
        ;;
    llm)
        BLOCK="llm"
        read -r -a CARDS <<<"${OT_PIPELINE_GPU_CARDS-1 2}"
        distinct_cards
        ((${#CARDS[@]} >= 2)) || {
            echo "mode llm needs two distinct cards (engine, then LLM) in OT_PIPELINE_GPU_CARDS: not measured" >&2; exit 4
        }
        START_FLAGS=(--with-llm-test)
        START_ENV=("ENGINE_GPU_DEVICE_ID=${CARDS[0]}" "LLM_TEST_GPU_DEVICE_ID=${CARDS[1]}")
        ;;
    *)
        echo "unknown mode: $MODE (2b, 2c, 2d, 2e or llm)" >&2; exit 2
        ;;
esac

cd "$REPO_ROOT"
OFFSET="$(python3 scripts/lib/port_blocks.py offset "$BLOCK")"

# The isolated tree a prod chain starts from (see the header); none for a dev-chain mode.
TREE=""
PREPARE=("${OT_SMOKE_PREPARE:-scripts/release-tests/isolated-prod-env.sh}" prepare lite --name "$BLOCK")

START=(env "${START_ENV[@]}" "$OPENTR" start "$START_MODE" --fresh "$BLOCK" --port-offset "$OFFSET" --local-images "$VERSION" "${START_FLAGS[@]}")
if [[ "$MODE" == "llm" ]]; then
    # run-e2e.sh --fresh resolves the stack's URLs; the vLLM port is offset like every fresh port.
    SMOKE_CMD=(env RUN_PIPELINE_SMOKE=1 "LLM_TEST_PORT=$((5195 + OFFSET))"
        "${OT_SMOKE_E2E:-scripts/test/e2e/run-e2e.sh}" --fresh "$BLOCK" backend/tests/e2e/test_full_pipeline_smoke.py -v -rs)
else
    SMOKE_CMD=("${SMOKE[@]}" --fresh "$BLOCK")
fi
DESTROY=("$OPENTR" fresh-destroy "$BLOCK" --yes --keep-images)

if [[ "$MODE" == 2e ]] && ((! DRY_RUN)); then
    # Before a card is spent: a cache that holds none of the matrix, or a card with no profile, is
    # NOT MEASURED, and the report names the sets and the provisioning command.
    "${SMOKE[0]}" --preflight || exit $?
fi

if ((DRY_RUN)); then
    [[ "$START_MODE" != prod ]] || echo "isolated tree: ${PREPARE[*]} --dir <fresh dir>" >&2
    echo "${START[*]}"
    echo "${SMOKE_CMD[*]}"
    echo "${DESTROY[*]}"
    exit 0
fi

if [[ "$START_MODE" == prod ]]; then
    mkdir -p .claude/tmp
    TREE="$(mktemp -d "$REPO_ROOT/.claude/tmp/smoke-$BLOCK.XXXXXX")"
    PREPARE_OUT="$("${PREPARE[@]}" --dir "$TREE")" || {
        rc=$?
        rm -rf -- "$TREE"
        echo "could not prepare the isolated prod tree (exit $rc)" >&2
        exit "$rc"
    }
    [[ "$PREPARE_OUT" == "$TREE" ]] || {
        rm -rf -- "$TREE"
        echo "the isolated-tree script did not name its tree: '$PREPARE_OUT'" >&2; exit 3
    }
    cd "$TREE"
fi

# Destroy the stack, then drop the isolated tree (its generated .env holds this run's secrets).
cleanup() {
    "${DESTROY[@]}" || echo "warning: fresh-destroy $BLOCK failed; remove it by hand" >&2
    if [[ -n "$TREE" ]]; then
        cd "$REPO_ROOT"
        rm -rf -- "$TREE"
    fi
}
trap cleanup EXIT

"${START[@]}"
rc=0
if [[ "$MODE" == "llm" ]]; then
    # pytest exits 0 when the smoke skips (opt-in missing, no LLM reachable); that is not a pass.
    LOG="$(mktemp)"
    trap 'rm -f "$LOG"; cleanup' EXIT
    "${SMOKE_CMD[@]}" > >(tee "$LOG") 2>&1 || rc=$?
    wait
    if ((rc == 0)) && { grep -Eq '[0-9]+ skipped|no tests ran' "$LOG" || ! grep -Eq '[0-9]+ passed' "$LOG"; }; then
        echo "llm smoke did not run to a pass (skipped or no tests ran): not measured" >&2
        rc=4
    fi
    exit "$rc"
fi
"${SMOKE_CMD[@]}" || rc=$?
exit "$rc"
