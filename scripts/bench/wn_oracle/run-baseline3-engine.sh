#!/bin/bash
# Baseline-3 through the Rust engine (LN-D): the three whole files of
# docs/results/benchmark-corpus/parity_baseline3.json as the app's own transcribe+diarize job against a
# running `ot-engine serve` (native Whisper large-v3-turbo + speakrs on one card), each file alone
# and then all three at once, scored with the parity scorers and set beside the v0.7.0 app
# baseline. See scripts/bench/wn_oracle/engine_baseline3.py for what each step writes.
#
# Usage: scripts/bench/wn_oracle/run-baseline3-engine.sh --gpu N --engine-bin BIN --operator-file F
#            --secret-file S --out DIR [options]
#
#   --gpu N              card the engine runs on, never GPU 0 (required)
#   --engine-bin BIN     the ot-engine binary (built with --features cuda-rtx30)
#   --operator-file F    operator config: scratch.root must contain the audio with no symlink on
#                        the way; auth.internal_secret_file must be --secret-file; the native
#                        Whisper dir, speakrs dir, [vad] and every pending value filled
#   --secret-file S      the engine's internal secret
#   --grpc ADDR          the engine's gRPC address (default 127.0.0.1:8711, from the config)
#   --out DIR            run directory
#   --refs DIR           ot-parity-ref/v1 trees (default <main checkout>/benchmark/parity_refs)
#   --v070 DIR           v0.7.0 baseline (default <main checkout>/benchmark/results/v080/
#                        baseline3/v070-app)
#   --step-timeout-min N budget of each step in minutes (default 60)
#   --only IDS           comma-separated recording ids of the manifest to run (default all three)
#   --family F           the family each job asks for: whisper (default), auto or parakeet
#   --model ID           an engine model id inside the family (default: the family's own)
#   --allow-reroute      send ON_UNSUPPORTED_REROUTE (the app's request for an unnamed model)
#   --align-languages L  comma-separated ISO 639-1 codes whose words the engine re-times by CTC
#                        forced alignment (RF-AL; needs a verified align-<code> set); default none
#   -h, --help
#
# The engine is started here under `timeout` and stopped with SIGTERM (its documented drain) when
# the jobs are done; it is this script's own child, nothing else is signalled. Environment:
# OT_FORBIDDEN_GPUS (default 0); WN_PYTHON (the engine client: default the main checkout's backend venv,
# which carries the app.engine_client package), WN_SCORER_PYTHON (the scorers, default scripts/bench/run-in-v070.sh).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=leg-common.sh
source "$here/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

gpu="" bin="" opfile="" secret="" grpc="127.0.0.1:8711" out="" refs="" v070="" step_timeout=60 only="" align=""
family="" model="" reroute=()
while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --engine-bin)
            bin="${2:-}"; shift 2
            ;;
        --operator-file)
            opfile="${2:-}"; shift 2
            ;;
        --secret-file)
            secret="${2:-}"; shift 2
            ;;
        --grpc)
            grpc="${2:-}"; shift 2
            ;;
        --out)
            out="${2:-}"; shift 2
            ;;
        --refs)
            refs="${2:-}"; shift 2
            ;;
        --v070)
            v070="${2:-}"; shift 2
            ;;
        --step-timeout-min)
            step_timeout="${2:-}"; shift 2
            ;;
        --only)
            only="${2:-}"; shift 2
            ;;
        --family)
            family="${2:-}"; shift 2
            ;;
        --model)
            model="${2:-}"; shift 2
            ;;
        --allow-reroute)
            reroute=(--allow-reroute); shift
            ;;
        --align-languages)
            align="${2:-}"; shift 2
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
[[ "$step_timeout" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min must be a whole number"
main_checkout="$(leg_main_checkout)" || leg_die "cannot resolve the main checkout"
refs="${refs:-$main_checkout/benchmark/parity_refs}"
v070="${v070:-$main_checkout/benchmark/results/v080/baseline3/v070-app}"
py="${WN_PYTHON:-$main_checkout/backend/venv/bin/python}"
scorer_py="${WN_SCORER_PYTHON:-$here/../run-in-v070.sh}"
for need in "$bin" "$opfile" "$secret" "$refs" "$v070" "$py"; do
    [[ -n "$need" && -e "$need" ]] || leg_die "missing '$need' (see --help)"
done
[[ -n "$out" ]] || leg_die "--out is required"
mkdir -p "$out"
# The manifest's files, narrowed to --only; every step below reads this copy.
files="$out/baseline_files.json"
python3 -c '
import json, sys
doc = json.load(open(sys.argv[1]))
only = [r for r in sys.argv[2].split(",") if r]
known = {f["recording_id"] for f in doc["files"]}
unknown = [r for r in only if r not in known]
if unknown:
    sys.exit(f"--only names recordings the manifest does not list: {unknown}")
if only:
    doc["files"] = [f for f in doc["files"] if f["recording_id"] in only]
json.dump(doc, open(sys.argv[3], "w"), indent=1)
' "$LEG_REPO/docs/results/benchmark-corpus/parity_baseline3.json" "$only" "$files" || leg_die "bad --only"

audio_root() {
    case "$1" in
        karpathy) echo "$main_checkout/backend/tests/eval/diarization_boundary_corpus/karpathy/karpathy_kwSVtQ7dziU" ;;
        datasets) echo "/mnt/nas/datasets/speech" ;;
        *) leg_die "unknown audio root '$1'" ;;
    esac
}
# Each recording's file: its corpus manifest names it under the root.
audio_args=()
while IFS=$'\t' read -r rid manifest root; do
    file="$(python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); print(next(f["filename"] for f in m["files"] if f["recording_id"]==sys.argv[2]))' \
        "$LEG_REPO/docs/results/benchmark-corpus/$manifest" "$rid")"
    [[ "$root" == karpathy ]] && file="$(basename "$file")"
    audio_args+=(--audio "$rid=$(audio_root "$root")/$file")
done < <(python3 -c 'import json,sys; [print(f["recording_id"], f["manifest"], f["audio_root"], sep="\t") for f in json.load(open(sys.argv[1]))["files"]]' \
    "$files")

# --gpu is an nvidia-smi index; CUDA numbers devices that way only under PCI_BUS_ID.
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu"
budget_s=$((step_timeout * 60 * 3))
timeout -s TERM "$budget_s" "$bin" serve --operator-file "$opfile" >"$out/engine.log" 2>&1 &
engine=$!
stop_engine() {
    if kill -0 "$engine" 2>/dev/null; then
        kill -TERM "$engine" 2>/dev/null || true
        wait "$engine" 2>/dev/null || true
    fi
}
trap stop_engine EXIT
for _ in $(seq 1 300); do
    "$bin" healthcheck --ready --operator-file "$opfile" >/dev/null 2>&1 && break
    kill -0 "$engine" 2>/dev/null || leg_die "the engine exited; see $out/engine.log"
    sleep 2
done
"$bin" healthcheck --ready --operator-file "$opfile" >/dev/null 2>&1 ||
    leg_die "the engine was not ready in 10 minutes; see $out/engine.log"
# `timeout` runs the engine as its child; that child is the process holding the card.
pid="$(pgrep -P "$engine" -x ot-engine || echo "$engine")"

leg_step "$step_timeout" "$py" "$here/engine_baseline3.py" run --grpc "$grpc" --secret-file "$secret" \
    --gpu "$gpu" --engine-pid "$pid" "${audio_args[@]}" "${reroute[@]}" \
    ${family:+--family "$family"} ${model:+--model "$model"} --out "$out" --align-languages "$align"
stop_engine
# A non-zero exit here means a concurrent transcript differed from its solo run: still scored.
leg_step "$step_timeout" "$py" "$here/engine_baseline3.py" hyp --out "$out" || echo "hyp: see $out/identity.json"

recording_ids="$(python3 -c 'import json,sys; print(",".join(f["recording_id"] for f in json.load(open(sys.argv[1]))["files"]))' \
    "$files")"
mkdir -p "$out/refs" "$out/scores"
while IFS=$'\t' read -r rid sub; do
    ln -sfn "$refs/$sub/$rid.json" "$out/refs/$rid.json"
done < <(python3 -c 'import json,sys; [print(f["recording_id"], f["refs"], sep="\t") for f in json.load(open(sys.argv[1]))["files"]]' \
    "$files")
karpathy_dir="$(audio_root karpathy)"
leg_v070_mounts "$out" -- "$refs" "$v070" /mnt/nas/datasets/speech "$karpathy_dir"
leg_step "$step_timeout" "$scorer_py" "$LEG_REPO/scripts/bench/score_asr_parity.py" --hyp "$out/hyp/engine" \
    --ref "$out/refs" --recordings "$recording_ids" --out "$out/scores/asr_engine.json"
for system in engine engine-rawdiar; do
    for rid in ${recording_ids//,/ }; do
        root=/mnt/nas/datasets/speech
        [[ "$rid" == karpathy_full ]] && root="$karpathy_dir"
        leg_step "$step_timeout" "$scorer_py" "$LEG_REPO/scripts/bench/score_diar_parity.py" --hyp "$out/hyp/$system" \
            --ref "$out/refs" --recordings "$rid" --rttm-root "$root" \
            --out "$out/scores/diar_${system}_$rid.json"
    done
done
leg_step 5 "$py" "$here/engine_baseline3.py" table --out "$out" --v070 "$v070"
