#!/bin/bash
# Shared by run-kernel-leg.sh and run-pipeline-leg.sh (native Whisper measurement legs). Sourced.
#
#   leg_check_gpu LIST      exit 2 unless LIST is device ordinals none of which is forbidden
#   leg_main_checkout       print the main checkout's path (works from any worktree)
#   leg_step TIMEOUT_MIN CMD...   print the command; run it under `timeout` unless --dry-run
#
# GPU 0 is never allowed (it runs unrelated work on this host). `scripts/lib/gate-container.sh`
# owns the ordinal check; OT_FORBIDDEN_GPUS (default 0, the variable scripts/run_benchmark.py
# reads) is honoured on top, so a legs refuses whatever the benchmark tooling refuses.

LEG_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LEG_DRY_RUN=0
# shellcheck source=../lib/gate-container.sh
source "$LEG_REPO/scripts/lib/gate-container.sh"

# The main checkout, where the git-ignored benchmark/ tree lives (a worktree has none of it):
# the parent of git's common dir, so it holds from any worktree.
leg_main_checkout() {
    local common
    common="$(git -C "$LEG_REPO" rev-parse --path-format=absolute --git-common-dir)" || return 1
    dirname "$common"
}

leg_die() {
    echo "$(basename "$0"): $*" >&2
    exit 2
}

leg_check_gpu() {
    local list="${1:-}" gpu bad
    [[ -n "$list" ]] || leg_die "--gpu is required (a card that is idle and is not GPU 0; see nvidia-smi)"
    gc_valid_gpu "$list" || leg_die "--gpu '$list' refused: use device ordinals, never GPU 0"
    IFS=, read -r -a _gpus <<<"$list"
    IFS=, read -r -a _forbidden <<<"${OT_FORBIDDEN_GPUS-0}"
    for gpu in "${_gpus[@]}"; do
        for bad in "${_forbidden[@]}"; do
            [[ -n "$bad" ]] || continue
            (( 10#$gpu != 10#$bad )) || leg_die "--gpu '$list' refused: GPU $bad is forbidden (OT_FORBIDDEN_GPUS)"
        done
    done
}

leg_step() {
    local minutes="$1"
    shift
    printf '+ %s\n' "$*"
    (( LEG_DRY_RUN == 0 )) || return 0
    # Every wait is bounded: a step that outlives its budget fails the leg, never hangs it.
    timeout "${minutes}m" "$@"
}
