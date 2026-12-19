#!/bin/bash
# Baseline-3: the native Whisper dev loop. The three whole files of
# docs/results/benchmark-corpus/parity_baseline3.json (Karpathy, AMI ES2004a, AMI IS1009a) through the
# v0.7.0 decode (faster-whisper 1.2.1 on CTranslate2) and through ot-whisper on the SAME windows,
# both scored against the hand labels, one side-by-side table. Re-run it after every Rust change.
#
# Usage: scripts/bench/wn_oracle/run-baseline3.sh --gpu N [options]
#
#   --gpu N              card to run on, never GPU 0 (required); check nvidia-smi first
#   --model NAME         turbo (default); native weights at <models-dir>/NAME, CTranslate2 at
#                        <fw-models-dir>/NAME (its tokenizer.json detokenizes the native side)
#   --beam N             beam width, 5 (default); 1 is greedy
#   --out DIR            run directory (default <main checkout>/benchmark/results/v080/baseline3/
#                        <git short sha>[-dirty]); hypotheses, scores, summary.json
#   --models-dir DIR     exported native weights (default $WN_MODELS_DIR, else
#                        <main checkout>/.claude/tmp/wn-models)
#   --fw-models-dir DIR  CTranslate2 models (default $WN_FW_MODELS_DIR, else
#                        <main checkout>/.claude/tmp/wn-fw-models)
#   --windows-from DIR   decode the speech regions in DIR/regions.json (ot-speech-regions/v1, written
#                        by scripts/bench/vad_source/regions.py windows) instead of Silero's: both
#                        engines then decode those windows (SX-2). Without it, Silero VAD as before
#   --refs DIR           ot-parity-ref/v1 trees (default <main checkout>/benchmark/parity_refs)
#   --native-device D    cuda (default: ot-whisper's CUDA lane, FP16, step graphs) or host (the
#                        FP32 reference: hours per file, use --limit-windows)
#   --limit-windows N    decode only the first N windows per file on the native side (a path
#                        check: its scores cover a fraction of each file and are not comparable)
#   --bench-bin PATH     run this prebuilt ot-whisper-bench instead of `cargo run` (an INT8 model needs
#                        a build with `--features kernels,int8`, which needs the patched cudakit)
#   --dry-run            print the commands and run none
#   --step-timeout-min N budget of each step in minutes (default 60)
#   -h, --help
#
# Environment: OT_FORBIDDEN_GPUS (default 0); WN_PYTHON, the interpreter for the scorers (default
# scripts/bench/run-in-v070.sh, the pinned v0.7.0 image); UV_CACHE_DIR (default <main checkout>/.claude/tmp/uv-cache);
# CARGO_TARGET_DIR (default <repo>/.claude/tmp/cargo-target/wn-legs). Audio and references are
# read in place, never copied; the run directory gets symlinks to the three references.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=leg-common.sh
source "$here/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

gpu="" model="turbo" beam=5 out="" models_dir="${WN_MODELS_DIR:-}" fw_dir="${WN_FW_MODELS_DIR:-}"
refs="" device="cuda" limit="" step_timeout=60 windows_from="" bench_bin=""
while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --model)
            model="${2:-}"; shift 2
            ;;
        --beam)
            beam="${2:-}"; shift 2
            ;;
        --out)
            out="${2:-}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:-}"; shift 2
            ;;
        --fw-models-dir)
            fw_dir="${2:-}"; shift 2
            ;;
        --refs)
            refs="${2:-}"; shift 2
            ;;
        --windows-from)
            windows_from="${2:-}"; shift 2
            ;;
        --native-device)
            device="${2:-}"; shift 2
            ;;
        --limit-windows)
            limit="${2:-}"; shift 2
            ;;
        --bench-bin)
            bench_bin="${2:-}"; shift 2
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
[[ "$gpu" =~ ^[0-9]+$ ]] || leg_die "--gpu takes one card"
[[ "$beam" =~ ^[1-8]$ ]] || leg_die "--beam must be 1..8"
[[ "$model" =~ ^[A-Za-z0-9._-]+$ ]] || leg_die "--model must be a directory name"
[[ "$device" == cuda || "$device" == host ]] || leg_die "--native-device must be cuda or host"
[[ -z "$limit" || "$limit" =~ ^[1-9][0-9]*$ ]] || leg_die "--limit-windows must be a positive number"
[[ "$step_timeout" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min must be a whole number"

regions_args=()
if [[ -n "$windows_from" ]]; then
    ((LEG_DRY_RUN == 1)) || [[ -f "$windows_from/regions.json" ]] ||
        leg_die "--windows-from '$windows_from' has no regions.json (see scripts/bench/vad_source/regions.py windows)"
    regions_args=(--speech-regions "$windows_from/regions.json")
fi

main_checkout="$(leg_main_checkout)" || leg_die "cannot resolve the main checkout (git rev-parse --git-common-dir)"
if [[ -z "$out" ]]; then
    sha="$(git -C "$LEG_REPO" rev-parse --short HEAD)"
    [[ -z "$(git -C "$LEG_REPO" status --porcelain --untracked-files=no)" ]] || sha="$sha-dirty"
    out="$main_checkout/benchmark/results/v080/baseline3/$sha"
fi
models_dir="${models_dir:-$main_checkout/.claude/tmp/wn-models}"
fw_dir="${fw_dir:-$main_checkout/.claude/tmp/wn-fw-models}"
refs="${refs:-$main_checkout/benchmark/parity_refs}"
py="${WN_PYTHON:-$here/../run-in-v070.sh}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$main_checkout/.claude/tmp/uv-cache}"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$LEG_REPO/.claude/tmp/cargo-target/wn-legs}"
if ((LEG_DRY_RUN == 0)); then
    for need in "$models_dir/$model" "$fw_dir/$model/tokenizer.json" "$refs" "$py"; do
        [[ -e "$need" ]] || leg_die "missing '$need' (see --help for the defaults)"
    done
fi

manifest="$LEG_REPO/docs/results/benchmark-corpus/parity_baseline3.json"
corpus="$LEG_REPO/docs/results/benchmark-corpus"
audio_root() {
    case "$1" in
        karpathy) echo "$main_checkout/backend/tests/eval/diarization_boundary_corpus/karpathy/karpathy_kwSVtQ7dziU" ;;
        datasets) echo "/mnt/nas/datasets/speech" ;;
        *) leg_die "unknown audio root '$1' in $manifest" ;;
    esac
}
# --gpu is an nvidia-smi index; CUDA numbers devices that way only under PCI_BUS_ID.
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu"
bench=(cargo run --release --locked --manifest-path "$LEG_REPO/engine/Cargo.toml" -p ot-whisper-bench --features kernels --)
if [[ -n "$bench_bin" ]]; then
    ((LEG_DRY_RUN == 1)) || [[ -x "$bench_bin" ]] || leg_die "--bench-bin '$bench_bin' is not an executable"
    bench=("$bench_bin")
fi
plan="$(python3 "$here/baseline3.py" plan --manifest "$manifest")"
recording_ids=""

cd "$LEG_REPO"
echo "baseline-3: model $model, beam $beam, gpu $gpu -> $out"
while IFS=$'\t' read -r files root list; do
    [[ "$files" != refs ]] || continue
    recording_ids="${recording_ids:+$recording_ids,}$list"
    leg_step "$step_timeout" "$here/oracle_real_faster_whisper.py" hyp --files "$corpus/$files" \
        --audio-root "$(audio_root "$root")" --recordings "$list" --model "$fw_dir/$model" \
        --beam "$beam" "${regions_args[@]}" --out "$out/fw"
done <<<"$plan"

limit_args=()
[[ -z "$limit" ]] || limit_args=(--limit-windows "$limit")
leg_step "$step_timeout" "${bench[@]}" transcribe --model "$models_dir/$model" --windows "$out/fw/windows" \
    --tokenizer "$fw_dir/$model/tokenizer.json" --recordings "$recording_ids" --beam "$beam" \
    --device "$device" "${limit_args[@]}" --out "$out/native"

leg_step 1 mkdir -p "$out/refs"
while IFS=$'\t' read -r kind rid sub; do
    [[ "$kind" == refs ]] || continue
    leg_step 1 ln -sfn "$refs/$sub/$rid.json" "$out/refs/$rid.json"
done <<<"$plan"
leg_v070_mounts "$out" -- "$refs" /mnt/nas/datasets/speech "$main_checkout/benchmark"
for side in fw native; do
    hyp_dir="$(leg_system_dir "$out/$side")"
    leg_step "$step_timeout" "$py" "$LEG_REPO/scripts/bench/score_asr_parity.py" --hyp "$hyp_dir" \
        --ref "$out/refs" --recordings "$recording_ids" --out "$out/scores.$side.json"
done
leg_step 5 python3 "$here/baseline3.py" table --manifest "$manifest" --out "$out"
