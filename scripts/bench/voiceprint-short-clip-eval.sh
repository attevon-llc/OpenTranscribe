#!/bin/bash
#
# FU-25 match-quality measurement: short clips cut from licence-cleared AMI meetings, diarized by
# speakrs from crates.io (`before`) and by speakrs with the U16 patch (`after`), each clip's
# voiceprint scored against the speaker's voiceprint from the whole meeting.
#
#   scripts/bench/voiceprint-short-clip-eval.sh [--mode cuda|cpu] [--gpu N] [--models-dir DIR]
#       [--manifest TSV] [--split test] [--out DIR] [--dry-run] [-- <example args>]
#
# Runs ot-engine-diar's `short_clip_match` example twice from the same source (the example uses
# speakrs directly, so the U16 recipe check of `load` does not refuse the `before` build):
#   before  cargo run --locked                         (crates.io speakrs 0.8.1)
#   after   scripts/lib/engine-patched-cargo.sh run   (engine/upstream patches applied)
# and prints both summaries: per clip length, the clips, the mean cosine of each clip's centroid
# to the speaker's reference voiceprint, and the top-1 accuracy against the meeting's speakers.
# Reports: <out>/before.json, <out>/after.json (default .claude/tmp/voiceprint-short-clip/).
#
# Defaults: the AMI test split (16 meetings, CC BY 4.0) from /mnt/nas/datasets/speech, clip
# lengths 3,5,8,12 s, 5 clips per speaker and length. Never GPU 0 (OT_FORBIDDEN_GPUS, default 0);
# CUDA_DEVICE_ORDER=PCI_BUS_ID so --gpu is nvidia-smi's index. Models: the manifest's `diar` set
# under MODEL_CACHE_DIR, as scripts/test/run-diarization-gpu-tests.sh resolves it.
#
# Exit codes: 0 both runs finished; 1 a run failed; 2 bad input or a refused card.

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/lib/model-cache-dir.sh
source "${PROJECT_ROOT}/scripts/lib/model-cache-dir.sh"

mode="cuda"
gpu="${ENGINE_GPU_DEVICE_ID:-1}"
models_dir=""
manifest=/mnt/nas/datasets/speech/MANIFEST.tsv
split="test"
out="${PROJECT_ROOT}/.claude/tmp/voiceprint-short-clip"
dry_run=0
extra=()

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }
die() {
    echo "voiceprint-short-clip-eval.sh: $*" >&2
    exit 2
}

while (($#)); do
    case "$1" in
        --mode)
            mode="${2:?--mode needs cuda or cpu}"; shift 2
            ;;
        --gpu)
            gpu="${2:?--gpu needs a device index}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:?--models-dir needs a directory}"; shift 2
            ;;
        --manifest)
            manifest="${2:?--manifest needs a file}"; shift 2
            ;;
        --split)
            split="${2:?--split needs a value}"; shift 2
            ;;
        --out)
            out="${2:?--out needs a directory}"; shift 2
            ;;
        --dry-run)
            dry_run=1; shift
            ;;
        --)
            shift
            extra=("$@"); break
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            usage >&2
            die "unknown argument: $1"
            ;;
    esac
done

[[ "$mode" == cuda || "$mode" == cpu ]] || die "--mode must be cuda or cpu"
features="cpu"
gpu_env=()
if [[ "$mode" == cuda ]]; then
    [[ "$gpu" =~ ^[0-9]+$ ]] || die "--gpu '$gpu' is not a device index"
    IFS=, read -r -a forbidden <<<"${OT_FORBIDDEN_GPUS-0}"
    for bad in "${forbidden[@]}"; do
        [[ -n "$bad" && "$gpu" == "$bad" ]] && die "GPU $gpu refused: it runs unrelated work on this host"
    done
    features="cuda-rtx30"
    gpu_env=(CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu")
fi
if [[ -z "$models_dir" ]]; then
    cache="$(resolve_model_cache_dir "$PROJECT_ROOT")"
    models_dir="$(compgen -G "${cache}/engine/speakrs/*" | head -n 1 || true)"
fi
((dry_run)) || [[ -d "$models_dir" ]] || die "no speakrs model directory (pass --models-dir)"
((dry_run)) || [[ -f "$manifest" ]] || die "no manifest at $manifest"

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-${PROJECT_ROOT}/.claude/tmp/cargo-target/voiceprint-short-clip}"
example=(-p ot-engine-diar --features "$features" --example short_clip_match --
    --models-dir "$models_dir" --manifest "$manifest" --split "$split" --mode "$mode")
mkdir -p "$out"

run() { # run <label> <cargo launcher...>
    local label="$1"
    shift
    echo "=== ${label}: $*" >&2
    ((dry_run)) && return 0
    (cd "${PROJECT_ROOT}/engine" && env "${gpu_env[@]}" "$@" run --release "${example[@]}" \
        --label "$label" --out "${out}/${label}.json" "${extra[@]}")
}

run before cargo --locked
run after "${PROJECT_ROOT}/scripts/lib/engine-patched-cargo.sh" "${PROJECT_ROOT}/engine" \
    "${PROJECT_ROOT}/.claude/tmp/engine-patched"
((dry_run)) && exit 0

python3 - "${out}/before.json" "${out}/after.json" <<'PY'
import json
import sys

before, after = (json.load(open(p))["summary"] for p in sys.argv[1:3])
print(f"{'clip s':>6} {'clips':>5} {'cosine before':>13} {'after':>7} {'top-1 before':>12} {'after':>7}")
for b, a in zip(before, after):
    fmt = lambda v: "n/a" if v is None else f"{v:.3f}"
    print(f"{b['clip_s']:>6} {b['clips']:>5} {fmt(b['mean_cosine']):>13} {fmt(a['mean_cosine']):>7} "
          f"{fmt(b['top1_accuracy']):>12} {fmt(a['top1_accuracy']):>7}")
PY
