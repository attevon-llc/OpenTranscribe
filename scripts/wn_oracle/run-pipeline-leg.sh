#!/bin/bash
# Pipeline leg (P-n) of the native Whisper track: score the native engine against faster-whisper on
# whole files (P3), then the throughput, VRAM and determinism sweeps (P4). The coordinator runs it,
# on a card with nothing else on it, never a lane.
#
# Usage: scripts/wn_oracle/run-pipeline-leg.sh --gpu N --out DIR [options]
#
#   --gpu N            card to measure on: an idle one, never GPU 0 (required)
#   --out DIR          e.g. docs/benchmark-results/v080/wn/P-2 (required)
#   --models LIST      turbo,large-v3 (default); native weights at <models-dir>/<name>, the
#                      faster-whisper model at <fw-models-dir>/<name>
#   --models-dir DIR   exported native weights (default: $WN_MODELS_DIR)
#   --fw-models-dir DIR   CTranslate2 models for the faster-whisper baseline (default: $WN_FW_MODELS_DIR)
#   --oracle DIR       O-real-T outputs per model, <oracle>/<model>/{reference.json,reference.safetensors},
#                      for the determinism step (default: $WN_ORACLE_DIR)
#   --beam LIST        1,5 (default); 1 is the greedy mode, 5 the beam-5 mode
#   --sets LIST        ami-test16,karpathy,karpathy-10m,ladder (default). The first three are
#                      scored; ladder is speed only (the sweep reads it)
#   --refs DIR         ot-parity-ref/v1 files (default benchmark/parity_refs; build them with
#                      scripts/parity/build_word_refs.py)
#   --dry-run          print the commands and run none
#   --step-timeout-min N   budget of each step in minutes (default 240)
#   -h, --help
#
# Environment: OT_FORBIDDEN_GPUS (default 0); WN_PYTHON, the interpreter for the scorers (default
# the backend venv, which has scipy and meeteval). Per model and beam the leg writes
#   <out>/<model>/fw/        faster-whisper hypotheses (once per leg) and their scores
#   <out>/<model>/native/    ot-whisper-bench hypotheses and their scores
#   <out>/<model>/gate-<set>-<mode>.md   parity_gate.py --family whisper --key-prefix wn.<set>.<mode>.
# plus <out>/sweep.json and <out>/<model>/determinism.json. The faster-whisper scores are also copied to
# docs/benchmark-results/v080/wn/fw/scores_<set>_<mode>.json, where the gate rules read their baseline.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=leg-common.sh
source "$here/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

gpu="" out="" models="turbo,large-v3" models_dir="${WN_MODELS_DIR:-}" fw_dir="${WN_FW_MODELS_DIR:-}" oracle="${WN_ORACLE_DIR:-}"
beams="1,5" sets="ami-test16,karpathy,karpathy-10m,ladder" refs="$LEG_REPO/benchmark/parity_refs" step_timeout=240
while (( $# )); do
    case "$1" in
        --gpu) gpu="${2:-}"; shift 2 ;;
        --out) out="${2:-}"; shift 2 ;;
        --models) models="${2:-}"; shift 2 ;;
        --models-dir) models_dir="${2:-}"; shift 2 ;;
        --fw-models-dir) fw_dir="${2:-}"; shift 2 ;;
        --oracle) oracle="${2:-}"; shift 2 ;;
        --beam) beams="${2:-}"; shift 2 ;;
        --sets) sets="${2:-}"; shift 2 ;;
        --refs) refs="${2:-}"; shift 2 ;;
        --dry-run) LEG_DRY_RUN=1; shift ;;
        --step-timeout-min) step_timeout="${2:-}"; shift 2 ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; leg_die "unknown argument '$1'" ;;
    esac
done
leg_check_gpu "$gpu"
[[ -n "$out" ]] || leg_die "--out is required"
[[ "$step_timeout" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min must be a whole number"
[[ "$beams" =~ ^[0-9]+(,[0-9]+)*$ ]] || leg_die "--beam must be a comma list of beam sizes"
if (( LEG_DRY_RUN == 0 )); then
    [[ -n "$models_dir" && -n "$fw_dir" && -n "$oracle" ]] || leg_die "--models-dir, --fw-models-dir and --oracle are required (or WN_MODELS_DIR, WN_FW_MODELS_DIR, WN_ORACLE_DIR)"
else
    models_dir="${models_dir:-<models-dir>}"
    fw_dir="${fw_dir:-<fw-models-dir>}"
    oracle="${oracle:-<oracle-dir>}"
fi
# The scorers import the backend's diarization metrics (scipy, meeteval): the backend venv has them.
py="${WN_PYTHON:-/mnt/nvm/repos/transcribe-app/backend/venv/bin/python}"

corpus="$LEG_REPO/docs/benchmark-corpus"
datasets="/mnt/nas/datasets/speech"
karpathy="/mnt/nvm/repos/transcribe-app/benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU"
ladder="/mnt/nvm/repos/transcribe-app/benchmark/test_audio"
# set -> files manifest, audio root, reference subdirectory ("-" = not scored)
set_files() {
    case "$1" in
        ami-test16) echo "$corpus/parity_ami_test16.json $datasets ami" ;;
        karpathy) echo "$corpus/parity_karpathy.json $karpathy karpathy" ;;
        karpathy-10m) echo "$corpus/parity_karpathy_10m.json $karpathy karpathy" ;;
        ladder) echo "$corpus/parity_ladder.json $ladder -" ;;
        *) leg_die "unknown set '$1' (ami-test16, karpathy, karpathy-10m, ladder)" ;;
    esac
}
set_key() { echo "${1//-/_}"; }
mode_name() { if [[ "$1" == 1 ]]; then echo greedy; else echo "beam$1"; fi; }

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$LEG_REPO/.claude/tmp/cargo-target/wn-legs}"
# --gpu is an nvidia-smi index; CUDA only numbers devices that way under PCI_BUS_ID (its
# default is FASTEST_FIRST, which on this host makes "1" the A6000 at 84:00).
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu"
bench=(cargo run --release --locked --manifest-path "$LEG_REPO/engine/Cargo.toml" -p ot-whisper-bench --)
fw=("$here/oracle_real_faster_whisper.py")
baseline_dir="$LEG_REPO/docs/benchmark-results/v080/wn/fw"

cd "$LEG_REPO"
IFS=, read -r -a model_list <<<"$models"
IFS=, read -r -a beam_list <<<"$beams"
IFS=, read -r -a set_list <<<"$sets"
for model in "${model_list[@]}"; do
    for set_name in "${set_list[@]}"; do
        read -r files root refsub <<<"$(set_files "$set_name")"
        key="$(set_key "$set_name")"
        for beam in "${beam_list[@]}"; do
            mode="$(mode_name "$beam")"
            dir="$out/$model"
            leg_step "$step_timeout" "${fw[@]}" hyp --files "$files" --audio-root "$root" --model "$fw_dir/$model" \
                --beam "$beam" --out "$dir/fw/hyp-$key-$mode"
            leg_step "$step_timeout" "${bench[@]}" transcribe --model "$models_dir/$model" --files "$files" \
                --audio-root "$root" --beam "$beam" --out "$dir/native/hyp-$key-$mode"
            [[ "$refsub" != "-" ]] || continue
            for side in fw native; do
                leg_step "$step_timeout" "$py" "$LEG_REPO/scripts/score_asr_parity.py" --hyp "$dir/$side/hyp-$key-$mode" \
                    --ref "$refs/$refsub" --out "$dir/$side/scores-$key-$mode.json"
            done
            leg_step 1 mkdir -p "$baseline_dir"
            leg_step 1 cp "$dir/fw/scores-$key-$mode.json" "$baseline_dir/scores_${key}_${mode}.json"
            leg_step 1 "$py" "$LEG_REPO/scripts/parity_gate.py" --scores "$dir/native/scores-$key-$mode.json" \
                --thresholds "$corpus/parity_thresholds.json" --family whisper --key-prefix "wn.$key.$mode." \
                --report "$dir/gate-$key-$mode.md"
        done
    done
done
leg_step "$step_timeout" "${bench[@]}" sweep --models-dir "$models_dir" --models "$models" --groups 1,2,4,8,16 \
    --beam "$beams" --report "$out/sweep.json"
# Determinism (LN-C2): the decode lane at G = 1 and 8 and in reverse refill order, on the O200 oracle
# windows. It runs on the device the bench's lane is built for (host FP32 until the CUDA lane device lands).
for model in "${model_list[@]}"; do
    leg_step 1 mkdir -p "$out/$model"
    leg_step "$step_timeout" "${bench[@]}" determinism --model "$models_dir/$model" --oracle "$oracle/$model" \
        --groups 1,8 --beam "$beams" --report "$out/$model/determinism.json"
done
echo "pipeline leg done: $out"
