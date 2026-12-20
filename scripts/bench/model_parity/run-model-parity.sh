#!/bin/bash
# Model parity: every non-Whisper model's Rust output against its cached Python oracle, one command
# (the Rust pipeline design notes). The coordinator runs it, never a lane.
#
# Usage: scripts/bench/model_parity/run-model-parity.sh (--model ID | --all) [options]
#
#   --model ID         one target (see --list); repeatable
#   --all              every target
#   --list             print the targets and exit
#   --side S           oracle | rust | both (default both). `oracle` fills the cache only
#   --gpu N            card for the Rust side: an idle one, never GPU 0 (default 1)
#   --date D           report date stamp (default today, YYYY-MM-DD)
#   --step-timeout-min N   budget of each step in minutes (default 90)
#   --no-lock          skip the shared host lock even when HOST_COORD_DIR is set
#   --dry-run          print the commands and run none
#   -h, --help
#
# What it does per target:
#   1. oracle: scripts/bench/model_parity/oracle_<model>.py on the CPU (CUDA_VISIBLE_DEVICES empty,
#      HF_HUB_OFFLINE=1, inside the pinned v0.7.0 image, python -I). Outputs are cached by input sha under
#      <work>/oracle/<model>/<key>/, so a rerun costs nothing.
#   2. rust: the tool named by the target's variable (OT_ENCODER_BENCH for the encoder models and
#      gender, OT_SPACY_EXAMPLE for spaCy and the Presidio port, OT_VAD_PARITY for silero-vad: the
#      ot-engine-vad example `vad_parity`, which also needs OT_ENGINE_TEST_MODELS), called as
#         $TOOL run --model <id> --inputs <work>/inputs --out <dir>
#      and expected to write the oracle's layout (outputs.json, tensors.safetensors). A target whose
#      tool is not set or not built is reported "not built yet" and counts as exit 3.
#   3. compare.py, then scripts/bench/parity_gate.py --family model --key-prefix mp.<target>. against
#      docs/results/benchmark-corpus/parity_thresholds.json.
#   4. reports: docs/results/benchmarks/v080/parity/<target>/<date>.{json,md}. Tier B targets
#      (multilingual toxicity) write under <work>/reports-local/ instead, never into docs/.
#
# Environment: MODEL_PARITY_WORK (default <main checkout>/benchmark/model_parity; must exist),
# MODEL_CACHE_DIR (engine models for OT_ENGINE_TEST_MODELS: <MODEL_CACHE_DIR>/engine),
# MODEL_PARITY_REPORTS (default docs/results/benchmarks/v080/parity), HOST_COORD_DIR (the shared
# host lock directory; unset = no lock), PARITY_PYTHON (default scripts/bench/run-in-v070.sh: the pinned v0.7.0 image), OT_FORBIDDEN_GPUS
# (default 0), OT_ENCODER_BENCH,
# OT_SPACY_EXAMPLE, OT_VAD_PARITY, OT_VAD_DEVICE.
# silero-vad scans on the CPU port by default. OT_VAD_DEVICE=cuda (passed through to the tool)
# makes `vad_parity` scan with the GPU Silero instead, on the card --gpu names; that needs the
# example built with `--features kernels`. The default stays the CPU port.
# Host rules ([M0] section 1): every run takes the shared lock `flock -s heavy.lock` and runs under
# nice -n 19; GPU legs set CUDA_DEVICE_ORDER=PCI_BUS_ID. Exit: 0 all passed, 1 a comparison or gate
# failed, 2 misuse, 3 nothing failed but a Rust tool is not built yet.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../wn_oracle/leg-common.sh
source "$here/../wn_oracle/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

models=() all=0 list=0 side=both gpu=1 stamp="$(date +%F)" step_timeout=90 use_lock=1
while (($#)); do
    case "$1" in
        --model)
            models+=("${2:-}"); shift 2
            ;;
        --all)
            all=1; shift
            ;;
        --list)
            list=1; shift
            ;;
        --side)
            side="${2:-}"; shift 2
            ;;
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --date)
            stamp="${2:-}"; shift 2
            ;;
        --step-timeout-min)
            step_timeout="${2:-}"; shift 2
            ;;
        --no-lock)
            use_lock=0; shift
            ;;
        --dry-run)
            LEG_DRY_RUN=1; shift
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

main="$(leg_main_checkout)"
work="${MODEL_PARITY_WORK:-$main/benchmark/model_parity}"
if ((! ${LEG_DRY_RUN:-0})) && [[ ! -d "$work" ]] && ((! list)); then
    leg_die "MODEL_PARITY_WORK folder missing: $work (create it or set MODEL_PARITY_WORK)"
fi
# shellcheck source=../../lib/model-cache-dir.sh
source "$LEG_REPO/scripts/lib/model-cache-dir.sh"
export OT_ENGINE_TEST_MODELS="${OT_ENGINE_TEST_MODELS:-$(resolve_model_cache_dir "$LEG_REPO")/engine}"
venv_python="${PARITY_PYTHON:-$here/../run-in-v070.sh}"
targets_tsv="$("$here/compare_targets.py" --list)"
if ((list)); then
    cut -f1,5 <<<"$targets_tsv" | sed 's/\t/\ttier /'
    exit 0
fi
[[ "$side" == oracle || "$side" == rust || "$side" == both ]] || leg_die "--side must be oracle, rust or both"
[[ "$step_timeout" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min must be a whole number"
[[ "$stamp" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || leg_die "--date must be YYYY-MM-DD"
leg_check_gpu "$gpu"
if ((all)); then
    mapfile -t models < <(cut -f1 <<<"$targets_tsv")
fi
((${#models[@]})) || leg_die "name --model ID (repeatable) or --all"
for m in "${models[@]}"; do
    [ "$(cut -f1 <<<"$targets_tsv" | grep -cx -- "$m")" -gt 0 ] || leg_die "unknown target '$m' (see --list)"
done

export MODEL_PARITY_WORK="$work"
# The image run writes the work tree; the compare step below adds its report folder.
export OT_V070_RW="$work"
coord="${HOST_COORD_DIR:-}"
lock=()
if ((use_lock)) && [[ -n "$coord" ]]; then
    [[ -d "$coord" ]] || ((LEG_DRY_RUN)) || leg_die "$coord missing: host coordination is required (or --no-lock)"
    lock=(flock -s "$coord/heavy.lock")
fi
cd "$LEG_REPO"

if ((! LEG_DRY_RUN)); then
    [[ -d "$work/inputs" ]] || leg_die "no inputs at $work/inputs: run scripts/bench/model_parity/build_sets.py"
    [[ -x "$venv_python" ]] || leg_die "no interpreter at $venv_python"
fi

# run_cpu CMD...: under the shared lock, niced, no GPU visible.
run_cpu() {
    leg_step "$step_timeout" env CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 HF_HOME="$work/hf-home" \
        MODEL_PARITY_WORK="$work" "${lock[@]}" nice -n 19 "$@"
}

failed=() unbuilt=() passed=()
for target in "${models[@]}"; do
    IFS=$'\t' read -r _ oracle oargs mdir tier tool_var <<<"$(grep -P "^${target}\t" <<<"$targets_tsv")"
    [[ "$oargs" == "-" ]] && oargs=""
    echo "== $target (tier $tier)"
    odir="$work/oracle/$mdir/<key>"
    if ((LEG_DRY_RUN)); then
        # shellcheck disable=SC2086  # oargs is a short word list (--model ID)
        run_cpu "$venv_python" -I "$here/$oracle" $oargs
    else
        mkdir -p "$work/logs"
        # shellcheck disable=SC2086 # $oargs is a short word list (--model ID) that must split here
        run_cpu "$venv_python" -I "$here/$oracle" $oargs | tee "$work/logs/$target.oracle.log"
        odir="$(sed -n 's/^ORACLE_DIR=//p' "$work/logs/$target.oracle.log" | tail -1)"
    fi
    if [[ "$side" == oracle ]]; then
        passed+=("$target (oracle only)")
        continue
    fi
    [[ -n "$odir" ]] || {
        failed+=("$target: the oracle printed no ORACLE_DIR"); continue
    }

    tool="${!tool_var:-}"
    if [[ -z "$tool" && "$tool_var" == OT_ENCODER_BENCH ]]; then
        candidate="${CARGO_TARGET_DIR:-$LEG_REPO/engine/target}/release/ot-encoder-bench"
        [[ -x "$candidate" ]] && tool="$candidate"
    fi
    if [[ -z "$tool" || ! -x "$tool" ]]; then
        echo "   not built yet: set $tool_var to the Rust tool for $target"
        unbuilt+=("$target")
        if ((LEG_DRY_RUN)); then echo "+ <$tool_var> run --model $mdir --inputs $work/inputs --out <dir>"; fi
        continue
    fi
    rdir="$work/rust/$mdir/$(basename "$odir")"
    leg_step "$step_timeout" env CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu" \
        "${lock[@]}" nice -n 19 "$tool" run --model "$mdir" --inputs "$work/inputs" --out "$rdir" || {
            failed+=("$target: the Rust tool failed"); continue
        }

    if [[ "$tier" == B ]]; then
        out="$work/reports-local/$target"
    else
        out="${MODEL_PARITY_REPORTS:-$LEG_REPO/docs/results/benchmarks/v080/parity}/$target"
    fi
    mkdir -p "$out"
    export OT_V070_RW="$work:$out"
    rc=0
    leg_step "$step_timeout" "$venv_python" -I "$here/compare.py" --target "$target" \
        --oracle "$odir" --rust "$rdir" --score-out "$out/$stamp.json" --report-md "$out/$stamp.md" \
        >/dev/null || rc=$?
    ((rc == 0 || rc == 1)) || {
        failed+=("$target: compare.py exit $rc"); continue
    }
    gate_rc=0
    leg_step "$step_timeout" "$venv_python" -I "$LEG_REPO/scripts/bench/parity_gate.py" \
        --scores "$out/$stamp.json" --thresholds "$LEG_REPO/docs/results/benchmark-corpus/parity_thresholds.json" \
        --family model --key-prefix "mp.$target." --report "$out/$stamp.gate.md" || gate_rc=$?
    if ((rc == 0 && gate_rc == 0)); then passed+=("$target"); else failed+=("$target: compare $rc, gate $gate_rc"); fi
done

echo "passed: ${passed[*]:-none}"
echo "not built yet: ${unbuilt[*]:-none}"
echo "failed: ${failed[*]:-none}"
if ((LEG_DRY_RUN)); then exit 0; fi
if ((${#failed[@]})); then exit 1; fi
if ((${#unbuilt[@]})); then exit 3; fi
exit 0
