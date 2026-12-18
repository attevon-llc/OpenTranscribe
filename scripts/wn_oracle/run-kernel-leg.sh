#!/bin/bash
# Kernel leg (K-n) of the native Whisper track: rebuild the Whisper kernels, then kernel parity
# (P1) and stage parity with token identity (P2). The coordinator runs it, never a lane.
#
# Usage: scripts/wn_oracle/run-kernel-leg.sh --gpu N --out FILE.json [options]
#
#   --gpu N            card to measure on: an idle one, never GPU 0 (required)
#   --out FILE         the leg's report, e.g. docs/results/benchmarks/v080/wn/<leg>.json (required)
#   --models LIST      turbo,large-v3 (default); a name is a directory under --models-dir
#   --models-dir DIR   exported native weights (default: $WN_MODELS_DIR)
#   --oracle DIR       the O-real-T output of oracle_real_transformers.py (default: $WN_ORACLE_DIR)
#   --set NAME         oracle window set, O20 or O200 (default O200)
#   --skip-build       reuse the committed kernel artifacts
#   --dry-run          print the commands and run none
#   --step-timeout-min N   budget of each step in minutes (default 30)
#   -h, --help
#
# Environment: WN_KERNEL_BUILDER_IMAGE (default ot-kernel-builder:32b93c1, built from
# engine/docker/Dockerfile.kernel-builder), CARGO_TARGET_DIR, OT_FORBIDDEN_GPUS (default 0).
# Steps (WN plan 3.4): 1. kernels build + check in the builder image through
# scripts/engine/kernel-builder.sh (no GPU, no network after its fetch);
# 2. `ot-whisper-bench kernels --all`; 3. `ot-whisper-bench stages` per model.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=leg-common.sh
source "$here/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

gpu="" out="" models="turbo,large-v3" models_dir="${WN_MODELS_DIR:-}" oracle="${WN_ORACLE_DIR:-}"
set_name="O200" skip_build=0 step_timeout=30
while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --out)
            out="${2:-}"; shift 2
            ;;
        --models)
            models="${2:-}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:-}"; shift 2
            ;;
        --oracle)
            oracle="${2:-}"; shift 2
            ;;
        --set)
            set_name="${2:-}"; shift 2
            ;;
        --skip-build)
            skip_build=1; shift
            ;;
        --dry-run)
            LEG_DRY_RUN=1; shift
            ;;
        --step-timeout-min)
            step_timeout="${2:-}"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            usage >&2
            leg_die "unknown argument '$1'"
            ;;
    esac
done
leg_check_gpu "$gpu"
[[ -n "$out" ]] || leg_die "--out is required"
[[ "$set_name" == O20 || "$set_name" == O200 ]] || leg_die "--set must be O20 or O200"
[[ "$step_timeout" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min must be a whole number"
if ((LEG_DRY_RUN == 0)); then
    [[ -n "$models_dir" && -n "$oracle" ]] || leg_die "--models-dir and --oracle are required (or WN_MODELS_DIR, WN_ORACLE_DIR)"
else
    models_dir="${models_dir:-<models-dir>}"
    oracle="${oracle:-<oracle-dir>}"
fi

builder="${WN_KERNEL_BUILDER_IMAGE:-ot-kernel-builder:32b93c1}"
target="${CARGO_TARGET_DIR:-$LEG_REPO/.claude/tmp/cargo-target/wn-legs}"
# `kernels` embeds the PTX/cubins the device cases load (ot-whisper's `kernels` feature).
bench=(cargo run --release --locked --manifest-path "$LEG_REPO/engine/Cargo.toml" -p ot-whisper-bench --features kernels --)

cd "$LEG_REPO"
if ((skip_build == 0)); then
    # Offline in the pinned image: fetch once with network, then build and check with none.
    export KERNEL_BUILDER_IMAGE="$builder"
    leg_step "$step_timeout" "$LEG_REPO/scripts/engine/kernel-builder.sh" fetch
    leg_step "$step_timeout" "$LEG_REPO/scripts/engine/kernel-builder.sh" build --project whisper
    leg_step "$step_timeout" "$LEG_REPO/scripts/engine/kernel-builder.sh" check --project whisper --rebuild
fi
# --gpu is an nvidia-smi index; CUDA only numbers devices that way under PCI_BUS_ID (its
# default is FASTEST_FIRST, which on this host makes "1" the A6000 at 84:00).
export CARGO_TARGET_DIR="$target" CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu"
leg_step "$step_timeout" "${bench[@]}" kernels --all --report "$out"
IFS=, read -r -a model_list <<<"$models"
for model in "${model_list[@]}"; do
    leg_step "$step_timeout" "${bench[@]}" stages --model "$models_dir/$model" --oracle "$oracle/$model" \
        --set "$set_name" --report "${out%.json}.stages-$model.json"
done
echo "kernel leg done: $out (commit the regenerated artifacts once: build(kernels): regenerate the Whisper kernel artifacts)"
