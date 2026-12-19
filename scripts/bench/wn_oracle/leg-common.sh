#!/bin/bash
# Shared by run-kernel-leg.sh and run-pipeline-leg.sh (native Whisper measurement legs). Sourced.
#
#   leg_check_gpu LIST      exit 2 unless LIST is device ordinals none of which is forbidden
#   leg_main_checkout       print the main checkout's path (works from any worktree)
#   leg_step TIMEOUT_MIN CMD...   print the command; run it under `timeout` unless --dry-run
#   leg_system_dir OUT      print the one hypothesis directory OUT/<system> a hypothesis run
#                           wrote (exit 2 unless exactly one); OUT/<system> under --dry-run
#
# GPU 0 is never allowed (it runs unrelated work on this host). `scripts/lib/gate-container.sh`
# owns the ordinal check; OT_FORBIDDEN_GPUS (default 0, the variable scripts/bench/run_benchmark.py
# reads) is honoured on top, so a legs refuses whatever the benchmark tooling refuses.

LEG_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
LEG_DRY_RUN=0
# shellcheck source=../../lib/gate-container.sh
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
            ((10#$gpu != 10#$bad)) || leg_die "--gpu '$list' refused: GPU $bad is forbidden (OT_FORBIDDEN_GPUS)"
        done
    done
}

leg_step() {
    local minutes="$1"
    shift
    printf '+ %s\n' "$*"
    ((LEG_DRY_RUN == 0)) || return 0
    # Every wait is bounded: a step that outlives its budget fails the leg, never hangs it.
    timeout "${minutes}m" "$@"
}

# A hypothesis run's --out holds the hypotheses in OUT/<system>/ and its timing, token and window
# files beside them (scripts/bench/wn_oracle/wn_hyp_files.py); the scorer reads only the former.
leg_system_dir() {
    local out="$1" dir
    local -a found=()
    if ((LEG_DRY_RUN)); then
        echo "$out/<system>"
        return 0
    fi
    [[ -d "$out" ]] || leg_die "no hypothesis run at '$out'"
    for dir in "$out"/*/; do
        dir="${dir%/}"
        [[ "$(basename "$dir")" != windows ]] || continue
        compgen -G "$dir/*.json" >/dev/null && found+=("$dir")
    done
    ((${#found[@]} == 1)) || leg_die "'$out' holds ${#found[@]} hypothesis directories (${found[*]:-none}); expected one system"
    echo "${found[0]}"
}

# leg_v070_mounts RW_DIR... -- RO_DIR...: export OT_V070_RW / OT_V070_RO for scripts/bench/run-in-v070.sh
# (the scorers run in the pinned v0.7.0 image and see only these paths). A directory that does not exist
# yet is left out, so a bind mount never creates it as root; a dry run lists them all.
leg_v070_mounts() {
    local dir list="" side=rw
    local -a rws=() ros=()
    for dir in "$@"; do
        if [[ "$dir" == -- ]]; then
            side=ro
            continue
        fi
        [[ -d "$dir" || "$LEG_DRY_RUN" == 1 ]] || continue
        if [[ "$side" == rw ]]; then rws+=("$dir"); else ros+=("$dir"); fi
    done
    list="$(
        IFS=:
        echo "${rws[*]}"
    )"
    export OT_V070_RW="$list"
    list="$(
        IFS=:
        echo "${ros[*]}"
    )"
    export OT_V070_RO="$list"
}
