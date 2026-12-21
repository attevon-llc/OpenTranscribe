#!/bin/bash
# Lite parity: do CPU (lite) voiceprints land in the GPU voiceprint space? Legs A, A2, B, C, then the gate.
#
# Usage: scripts/bench/lite_parity/run-lite-parity.sh --gpu N --models-dir D [options]
#
#   --gpu N              the booked card for legs A and A2: idle, never GPU 0 (required unless --legs
#                        names neither a nor embed)
#   --models-dir D       the provisioned speakrs model directory (required for legs a and embed)
#   --set NAME           recording set (default xs8: 8 AMI meetings, 8 participants in 4 meetings each)
#   --recipes LIST       vendor-turn recipes of the C legs (default clean,shift:+0.25,shift:-0.25,late_off:0.5,coarse:1.0)
#   --legs LIST          a,plan,embed,score (default all, in that order)
#   --a-key ID           leg A's chunk key (default: the one rust-speakrs cuda chunk key in the bank)
#   --cpu-threads N      threads of the CPU legs (RAYON_NUM_THREADS; default 8)
#   --out DIR            results (default <main>/benchmark/results/v080/lite-parity/<date>)
#   --step-timeout-min N budget of each step (default 240)
#   --dry-run            print the commands and run none
#   -h, --help
#
# Legs (docs/results/benchmarks/v080/lite-parity/README.md, thresholds fixed before any run):
#   A   GPU diarization of each recording (speaker_bank/run-bank.sh, producer rust-speakrs): the
#       centroids a full install stores as voiceprints.
#   A2  GPU Embed (TF32, the card profile) over the app's windows of A's turns: the control that
#       tells the device apart from the pooling.
#   B   CPU Embed (FP32, the lite engine) over the same windows: what lite computes for these turns.
#   C   CPU Embed over simulated vendor turns (vendor_sim recipes): what lite computes from a cloud
#       provider's speaker labels.
# Score: space.py compare / separation / decisions, then parity_gate.py over the lite.* rules.
# A2, B and C run `diar_bank embed` (the engine's EmbedStage) from one binary built with the
# cuda-rtx30 and cpu features. Exit: 0 every lite gate passed, 1 a lite gate failed, 2 bad input.
# Environment: CARGO_TARGET_DIR, OT_FORBIDDEN_GPUS (default 0), OT_SPEAKER_BANK_ROOT, HOST_COORD_DIR.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../wn_oracle/leg-common.sh
source "$here/../wn_oracle/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

gpu="" models_dir="" set_name="xs8" recipes="clean,shift:+0.25,shift:-0.25,late_off:0.5,coarse:1.0"
legs="a,plan,embed,score" a_key="" cpu_threads=8 out="" step_timeout=240
while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:-}"; shift 2
            ;;
        --set)
            set_name="${2:-}"; shift 2
            ;;
        --recipes)
            recipes="${2:-}"; shift 2
            ;;
        --legs)
            legs="${2:-}"; shift 2
            ;;
        --a-key)
            a_key="${2:-}"; shift 2
            ;;
        --cpu-threads)
            cpu_threads="${2:-}"; shift 2
            ;;
        --out)
            out="${2:-}"; shift 2
            ;;
        --step-timeout-min)
            step_timeout="${2:-}"; shift 2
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
has_leg() { [[ ",$legs," == *",$1,"* ]]; }
[[ "$step_timeout" =~ ^[0-9]+$ && "$cpu_threads" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min and --cpu-threads are whole numbers"
if has_leg a || has_leg embed; then
    leg_check_gpu "$gpu"
    [[ -n "$models_dir" ]] || leg_die "--models-dir is required for legs a and embed"
fi

main="$(leg_main_checkout)"
export OT_SPEAKER_BANK_ROOT="${OT_SPEAKER_BANK_ROOT:-$main/benchmark/speaker_bank}"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$LEG_REPO/.claude/tmp/cargo-target/bank}"
out="${out:-$main/benchmark/results/v080/lite-parity/$(date +%F)}"
py="$main/backend/venv/bin/python"
bank=("$py" "$LEG_REPO/scripts/bench/speaker_bank/bank.py")
space=("$py" "$LEG_REPO/scripts/bench/speaker_bank/space.py")
gate=("$py" "$LEG_REPO/scripts/bench/parity_gate.py" --thresholds "$LEG_REPO/docs/results/benchmark-corpus/parity_thresholds.json" --family voiceprint)
tsv="$out/recordings.tsv"
# One feature set for every leg, so leg A's build serves A2, B and C (run-bank.sh runs CUDA unless it is `cpu`).
features="cuda-rtx30,cpu"
IFS=, read -r -a recipe_list <<<"$recipes"
slug() { printf '%s' "$1" | sed 's/:/_/g; s/@/_at_/g; s#/#_#g'; }

find_key() {
    ((LEG_DRY_RUN == 0)) || {
        echo "<key:$*>"; return 0
    }
    "$py" "$here/find_key.py" --root "$OT_SPEAKER_BANK_ROOT" "$@"
}

# One `diar_bank embed` run: mode, math, segmentation, items directory, device list.
embed_leg() {
    local mode="$1" math="$2" seg="$3" items="$4" devices="$5"
    leg_step "$step_timeout" env -C "$LEG_REPO/engine" CUDA_DEVICE_ORDER=PCI_BUS_ID \
        CUDA_VISIBLE_DEVICES="$devices" RAYON_NUM_THREADS="$cpu_threads" nice -n 19 cargo --locked xtask patched \
        run --release -p ot-engine-diar --features "$features" --example diar_bank -- embed \
        --models-dir "$models_dir" --recordings "$tsv" --bank-root "$OT_SPEAKER_BANK_ROOT" \
        --items-dir "$items" --segmentation "$seg" --mode "$mode" --math "$math" \
        --code-commit "$(git -C "$LEG_REPO" rev-parse HEAD)"
}

mkdir -p "$out"
((LEG_DRY_RUN)) || "${bank[@]}" recordings --set "$set_name" >"$tsv"

if has_leg a; then
    leg_step "$step_timeout" "$LEG_REPO/scripts/bench/speaker_bank/run-bank.sh" --gpu "$gpu" \
        --set "$set_name" --producers rust-speakrs --models-dir "$models_dir" --rust-features "$features" \
        --step-timeout-min "$step_timeout"
fi
a_key="${a_key:-$(find_key --producer rust-speakrs --kind chunk --execution cuda)}"
sys_seg="system:$a_key"
sys_items="$out/items/system_$a_key"

if has_leg plan; then
    leg_step 30 "$py" "$here/plan_items.py" --set "$set_name" --chunk-key "$a_key" --out "$sys_items"
    refs=()
    if [[ -f "$tsv" ]]; then
        while IFS=$'\t' read -r dataset id _; do refs+=("$main/benchmark/parity_refs/$dataset/$id.json"); done <"$tsv"
    fi
    for r in "${recipe_list[@]}"; do
        leg_step 30 "$py" "$LEG_REPO/scripts/bench/vendor_sim/timeline.py" build --ref "${refs[@]}" \
            --recipe "$r" --seed 1 --out "$out/vendor"
        leg_step 30 "$py" "$LEG_REPO/scripts/bench/vendor_sim/timeline.py" items \
            --timeline "$out/vendor/$(slug "$r")"/*.timeline.json
    done
fi

if has_leg embed; then
    embed_leg cuda tf32 "$sys_seg" "$sys_items" "$gpu"
    embed_leg cpu fp32 "$sys_seg" "$sys_items" ""
    for r in "${recipe_list[@]}"; do
        embed_leg cpu fp32 "vendor-sim:$(slug "$r")" "$out/vendor/$(slug "$r")" ""
    done
    leg_step 5 "${bank[@]}" verify --write-manifest
    leg_step 30 "${bank[@]}" verify
fi

has_leg score || exit 0
a2_key="$(find_key --producer rust-embed --execution cuda --segmentation "$sys_seg")"
b_key="$(find_key --producer rust-embed --execution cpu --segmentation "$sys_seg")"
verdicts="$out/verdicts.tsv"
((LEG_DRY_RUN)) || printf 'row\tgate\texit\tscores\n' >"$verdicts"
status=0
# One space.py study into its own directory, then the gate of its rules; the verdict is recorded.
score() {
    local row="$1" prefix="$2" lite="$3"
    shift 3
    local dir="$out/scores/$row" rc=0
    leg_step 30 "${space[@]}" "$@" --set "$set_name" --row "$row" --out "$dir"
    ((LEG_DRY_RUN == 0)) || return 0
    local -a files=("$dir"/*.score.json)
    ((${#files[@]} == 1)) || leg_die "$row: expected one score file in $dir, found ${#files[@]}"
    local file="${files[0]}"
    "${gate[@]}" --scores "$file" --key-prefix "$prefix" --report "$dir/gate.md" || rc=$?
    printf '%s\t%s\t%s\t%s\n' "$row" "$prefix" "$rc" "$file" >>"$verdicts"
    if [[ "$lite" == yes ]] && ((rc > status)); then status=$rc; fi
}
score L-1 lite.device. yes compare --a "$a2_key" --b "$b_key" --pair label
score L-2 lite.pair. yes compare --a "$a_key" --b "$b_key" --pair label
score L-4 lite.decisions. yes decisions --paths "$a_key" "$b_key"
# The control: A against itself (compare skips a speaker's own pair; separation writes only the margin).
score L-control lite.control. no compare --a "$a_key" --b "$a_key" --pair label
score S-4 sx3.s4. no compare --a "$a_key" --b "$a2_key" --pair label
for r in "${recipe_list[@]}"; do
    c_key="$(find_key --producer rust-embed --execution cpu --segmentation "vendor-sim:$(slug "$r")")"
    score "L-5-$(slug "$r")" lite.pair. yes compare --a "$a_key" --b "$c_key" --pair participant
    score "L-7-$(slug "$r")" lite.decisions. yes decisions --paths "$a_key" "$c_key"
done
if ((LEG_DRY_RUN)); then
    echo "lite parity: dry run, nothing measured"
    exit 0
fi
column -t -s $'\t' "$verdicts"
echo "lite parity: exit $status (0 every lite gate passed; read L-control before a pair failure)"
exit "$status"
