#!/bin/bash
#
# Run one of the smoke legs (2b, 2c, 2d) of the test pipeline on its own fresh stack built from the
# release images: start the stack on the leg's port block, run the existing smoke against it, and
# always destroy the stack afterwards.
#
# Usage:
#   scripts/test/smoke-on-built.sh <2b|2c|2d> <version> [--dry-run]
#   scripts/test/smoke-on-built.sh --help
#
#   2b  GPU scaling smoke     block smoke-b, --gpu-scale on the cards of OT_PIPELINE_GPU_CARDS
#                             (space list; default 1 2), scripts/test/gpu-scale-smoke.sh
#   2c  engine readiness      block smoke-c, scripts/engine/engine-smoke.sh
#   2d  lite (CPU-only)       block smoke-d, --lite, scripts/test/lite-smoke.sh
#
# The fresh name is the block name (scripts/cli/opentr-fresh.sh turns any name into a slug), the
# port offset comes from scripts/lib/port_blocks.py. The destroy keeps the images: the later legs
# of the pipeline need the built ones.
#
# Overrides, for tests only: OT_SMOKE_OPENTR (default ./opentr.sh).
#
# Exit codes: the smoke's (0 pass, 1 fail, 4 not measured); 2 for a misuse; the start's code when
# the stack does not come up.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OPENTR="${OT_SMOKE_OPENTR:-./opentr.sh}"

usage() { sed -n '3,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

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

START_FLAGS=()
START_ENV=()
case "$MODE" in
    2b)
        BLOCK="smoke-b"
        SMOKE=(scripts/test/gpu-scale-smoke.sh)
        read -r -a CARDS <<<"${OT_PIPELINE_GPU_CARDS:-1 2}"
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
        START_FLAGS=(--lite)
        ;;
    *)
        echo "unknown mode: $MODE (2b, 2c or 2d)" >&2; exit 2
        ;;
esac

cd "$REPO_ROOT"
OFFSET="$(python3 scripts/lib/port_blocks.py offset "$BLOCK")"

START=(env "${START_ENV[@]}" "$OPENTR" start dev --fresh "$BLOCK" --port-offset "$OFFSET" --local-images "$VERSION" "${START_FLAGS[@]}")
SMOKE_CMD=("${SMOKE[@]}" --fresh "$BLOCK")
DESTROY=("$OPENTR" fresh-destroy "$BLOCK" --yes --keep-images)

if ((DRY_RUN)); then
    echo "${START[*]}"
    echo "${SMOKE_CMD[*]}"
    echo "${DESTROY[*]}"
    exit 0
fi

cleanup() { "${DESTROY[@]}" || echo "warning: fresh-destroy $BLOCK failed; remove it by hand" >&2; }
trap cleanup EXIT

"${START[@]}"
rc=0
"${SMOKE_CMD[@]}" || rc=$?
exit "$rc"
