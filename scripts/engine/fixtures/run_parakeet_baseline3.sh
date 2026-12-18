#!/bin/bash
# Baseline-3 through the engine's Parakeet backend (L2-A): the three whole files of
# docs/results/benchmark-corpus/parity_baseline3.json (Karpathy, AMI ES2004a, AMI IS1009a) decoded by
# `asr_file --backend parakeet-tdt-0_6b-v{2,3}`, then scored against the hand labels with
# scripts/bench/score_asr_parity.py next to the v0.7.0 Whisper baseline.
#
# Usage: scripts/engine/fixtures/run_parakeet_baseline3.sh --model-dir DIR --out DIR [options]
#
#   --model v3|v2        checkpoint (default v3); the engine id is parakeet-tdt-0_6b-<model>
#   --model-dir DIR      the pinned files: model.safetensors and the vocabulary (required)
#   --out DIR            run directory: hyp/, logs/, scores/ (required)
#   --offset-ms N        timing offset to calibrate with (default: the descriptor's)
#   --vad silero|energy  the VAD that feeds the planner (default silero; energy is for timing the
#                        GPU alone, its slice cuts differ)
#   --gpu N              CUDA card by PCI bus order, never 0 (default 1)
#   --refs DIR           ot-parity-ref/v1 tree (default <main checkout>/benchmark/parity_refs)
#   --baseline FILE      the v0.7.0 pooled score (default the baseline-3 v070-app run)
#   -h, --help
#
# Needs the patched scriptrs (engine/README.md, "Patched upstream crates") and builds
# `cargo build --release -p ot-engine-asr --example asr_file --features test-fakes,parakeet`
# into CARGO_TARGET_DIR (default <repo>/.claude/tmp/cargo-target/parakeet-b3) unless that binary
# exists. Silero needs ORT_DYLIB_PATH (libonnxruntime) and SILERO_MODEL (silero_vad_v6.onnx).
# Runs under the shared host lock (`flock -o -s "$HOST_COORD_DIR/heavy.lock" nice -n 19`) when
# HOST_COORD_DIR is set.
# The scorer needs SCORE_PYTHON, an interpreter with meeteval and scipy (the backend venv).
set -euo pipefail

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

model=v3 model_dir="" out="" offset="" vad=silero gpu=1 refs="" baseline=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --model)
            model="$2"; shift 2
            ;;
        --model-dir)
            model_dir="$2"; shift 2
            ;;
        --out)
            out="$2"; shift 2
            ;;
        --offset-ms)
            offset="$2"; shift 2
            ;;
        --vad)
            vad="$2"; shift 2
            ;;
        --gpu)
            gpu="$2"; shift 2
            ;;
        --refs)
            refs="$2"; shift 2
            ;;
        --baseline)
            baseline="$2"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            usage >&2; exit 2
            ;;
    esac
done
[[ -n "$model_dir" && -n "$out" ]] || {
    usage >&2; exit 2
}
[[ "$gpu" != 0 ]] || {
    echo "GPU 0 is never used" >&2; exit 2
}
case "$model" in v2 | v3) ;; *)
    echo "--model is v2 or v3" >&2; exit 2
    ;;
esac

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
main="$(git -C "$repo" worktree list --porcelain | sed -n '1s/^worktree //p')"
refs="${refs:-$main/benchmark/parity_refs}"
baseline="${baseline:-$main/benchmark/results/v080/baseline3/v070-app/scores/asr_b3_pooled.json}"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$repo/.claude/tmp/cargo-target/parakeet-b3}"
bin="$CARGO_TARGET_DIR/release/examples/asr_file"
lock=()
[[ -n "${HOST_COORD_DIR:-}" ]] && lock=(flock -o -s "$HOST_COORD_DIR/heavy.lock" nice -n 19)

if [[ ! -x "$bin" ]]; then
    (cd "$repo/engine" && "${lock[@]}" cargo build --release -p ot-engine-asr \
        --example asr_file --features test-fakes,parakeet)
fi

mkdir -p "$out/hyp" "$out/logs" "$out/scores" "$out/refs"
for rid in ES2004a IS1009a; do ln -sf "$refs/ami/$rid.json" "$out/refs/$rid.json"; done
ln -sf "$refs/karpathy/karpathy_full.json" "$out/refs/karpathy_full.json"

vad_args=(--vad "$vad")
if [[ "$vad" = silero ]]; then
    vad_args+=(--silero-model "${SILERO_MODEL:?set SILERO_MODEL to silero_vad_v6.onnx}")
fi
offset_args=()
[[ -z "$offset" ]] || offset_args=(--timing-offset-ms "$offset")

decode() { # recording id, wav
    CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu" "${lock[@]}" "$bin" \
        --backend "parakeet-tdt-0_6b-$model" --audio "$2" --out "$out/hyp/$1.json" \
        --recording-id "$1" --model-dir "$model_dir" --stage-dir "$out/stage" \
        "${vad_args[@]}" "${offset_args[@]}" >"$out/logs/$1.log" 2>&1
}
decode ES2004a /mnt/nas/datasets/speech/ami/audio/ES2004a.Mix-Headset.wav
decode IS1009a /mnt/nas/datasets/speech/ami/audio/IS1009a.Mix-Headset.wav
decode karpathy_full \
    "$main/backend/tests/eval/diarization_boundary_corpus/karpathy/karpathy_kwSVtQ7dziU/audio.wav"

"${SCORE_PYTHON:?set SCORE_PYTHON}" "$repo/scripts/bench/score_asr_parity.py" \
    --hyp "$out/hyp" --ref "$out/refs" --out "$out/scores/asr_b3_pooled.json"
echo "scores: $out/scores/asr_b3_pooled.json (v0.7.0 baseline: $baseline)"
