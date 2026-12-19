#!/bin/bash
# Compute the missing speaker bank keys for a recording set, on one GPU, under the host lock.
#
# Usage: scripts/bench/speaker_bank/run-bank.sh --gpu N [--set small] [--producers LIST] [options]
#
#   --gpu N              card to use: idle, never GPU 0 (required)
#   --set NAME           recording set of docs/results/benchmark-corpus/speaker_bank_sets.json (default small)
#   --producers LIST     reference, v070-pyannote, v070-native, rust-speakrs (default: reference)
#   --v070-image IMAGE   the v0.7.0 backend image for v070-pyannote and v070-native (default: the pin of
#                        scripts/bench/v070-oracle/IMAGE; `reference` always runs in that pinned image)
#   --baseline-commit C  recorded as code_commit of the v0.7.0 producers (default a213e319d)
#   --sidecar-url URL    running v0.7.0 diar-native sidecar (v070-native)
#   --native-models-dir D  that sidecar's /models export; its *.onnx are hashed into the key
#   --shared-dir D       host directory the sidecar mounts as /scratch/opentranscribe/diar (v070-native
#                        posts WAV paths there; the sidecar must see the same files)
#   --models-dir D       speakrs model directory (rust-speakrs)
#   --rust-features F    cargo feature of ot-engine-diar for rust-speakrs: cuda-rtx30 (default) | cuda | cpu
#   --dry-run            print the commands and run none
#   --step-timeout-min N budget of each step in minutes (default 240)
#   -h, --help
#
# Order: take the shared host lock when HOST_COORD_DIR is set (nice -n 19, one overlap.owner
# line), verify the bank, labels,
# each producer, pin the new files (`bank.py verify --write-manifest`, new lines only), verify again.
# Commit speaker_bank.sha256 + speaker_bank_keys.json alone. CUDA_DEVICE_ORDER=PCI_BUS_ID: --gpu is
# nvidia-smi's index, not CUDA's default order.
# Environment: CARGO_TARGET_DIR, OT_FORBIDDEN_GPUS (default 0), OT_SPEAKER_BANK_ROOT, HF_HOME (the
# Hugging Face cache mounted read-only into the v0.7.0 container; default ~/.cache/huggingface).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../wn_oracle/leg-common.sh
source "$here/../wn_oracle/leg-common.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

args=("$@") # the lock re-exec below needs them after the loop shifts them away
gpu="" set_name="small" producers="reference" image="" commit="a213e319d" sidecar="" native_models="" shared_dir=""
models_dir="" rust_features="cuda-rtx30" step_timeout=240
while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --set)
            set_name="${2:-}"; shift 2
            ;;
        --producers)
            producers="${2:-}"; shift 2
            ;;
        --v070-image)
            image="${2:-}"; shift 2
            ;;
        --baseline-commit)
            commit="${2:-}"; shift 2
            ;;
        --sidecar-url)
            sidecar="${2:-}"; shift 2
            ;;
        --native-models-dir)
            native_models="${2:-}"; shift 2
            ;;
        --shared-dir)
            shared_dir="${2:-}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:-}"; shift 2
            ;;
        --rust-features)
            rust_features="${2:-}"; shift 2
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
[[ "$step_timeout" =~ ^[0-9]+$ ]] || leg_die "--step-timeout-min must be a whole number"
IFS=, read -r -a plist <<<"$producers"
for p in "${plist[@]}"; do
    case "$p" in
        reference | rust-speakrs) ;;
        v070-pyannote) ;;
        v070-native) [[ -n "$shared_dir" ]] || leg_die "$p needs --shared-dir" ;;
        *) leg_die "unknown producer '$p'" ;;
    esac
done

main="$(leg_main_checkout)"
image="${image:-$(tr -d '[:space:]' <"$here/../v070-oracle/IMAGE")}"
export OT_SPEAKER_BANK_ROOT="${OT_SPEAKER_BANK_ROOT:-$main/benchmark/speaker_bank}"
py="$main/backend/venv/bin/python"
bank=("$py" "$here/bank.py")

# The shared host lock ([M0] section 1), when HOST_COORD_DIR names one: re-exec once under
# flock -s and nice, with one overlap line.
if [[ -z "${OT_BANK_LOCKED:-}" && "$LEG_DRY_RUN" == 0 && -n "${HOST_COORD_DIR:-}" ]]; then
    coord="$HOST_COORD_DIR"
    line="opentranscribe | speaker bank $set_name ($producers) on GPU $gpu | since $(date -Is)"
    echo "$line" >>"$coord/overlap.owner"
    # shellcheck disable=SC2064 # the trap string is expanded now on purpose, freezing $line and $coord when it is set
    trap "grep -vxF '$line' '$coord/overlap.owner' >'$coord/overlap.owner.$$' || true; mv '$coord/overlap.owner.$$' '$coord/overlap.owner'" EXIT
    OT_BANK_LOCKED=1 flock -s "$coord/heavy.lock" nice -n 19 "${BASH_SOURCE[0]}" "${args[@]}"
    exit $?
fi

export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu"
leg_step 5 "${bank[@]}" verify
leg_step 30 "${bank[@]}" export --set "$set_name" --labels-only
tsv="$LEG_REPO/.claude/tmp/bank-$set_name.tsv"
for p in "${plist[@]}"; do
    case "$p" in
        reference)
            # pyannote is not in the host venv: the pinned v0.7.0 image runs it (the bank root is rw).
            export HF_HOME="${HF_HOME:-$HOME/.cache/huggingface}" HF_HUB_OFFLINE=1
            leg_step "$step_timeout" "$here/../run-in-v070.sh" --gpu "$gpu" --rw "$OT_SPEAKER_BANK_ROOT" \
                --ro "$HF_HOME" --ro /mnt/nas/datasets/speech \
                --ro "$main/backend/tests/eval/diarization_boundary_corpus" "$here/bank.py" \
                export --set "$set_name" --producers reference --device cuda
            ;;
        v070-pyannote | v070-native)
            # In the v0.7.0 image: the environment that shipped (Python 3.13, the fork, torch).
            # scripts/ and the corpus manifests are bind-mounted over a /bank tree; the bank root is rw.
            leg_step "$step_timeout" docker run --rm --gpus "device=$gpu" --network host \
                -e OT_SPEAKER_BANK_ROOT=/bank/root -e OT_BANK_CODE_COMMIT="$commit" -e HF_HUB_OFFLINE=1 \
                -e HF_HOME=/bank/hf -v "${HF_HOME:-$HOME/.cache/huggingface}:/bank/hf:ro" \
                -e CUDA_DEVICE_ORDER=PCI_BUS_ID -e OT_BANK_NATIVE_MODELS_DIR=/bank/native-models \
                -v "$LEG_REPO/scripts:/bank/scripts:ro" -v "$LEG_REPO/docs:/bank/docs:ro" \
                -v "$OT_SPEAKER_BANK_ROOT:/bank/root" -v /mnt/nas/datasets/speech:/mnt/nas/datasets/speech:ro \
                -v "$main/backend/tests/eval/diarization_boundary_corpus:$main/backend/tests/eval/diarization_boundary_corpus:ro" \
                ${native_models:+-v "$native_models:/bank/native-models:ro"} \
                ${shared_dir:+-v "$shared_dir:/scratch/opentranscribe/diar"} \
                "$image" python /bank/scripts/bench/speaker_bank/bank.py \
                --manifest /bank/docs/results/benchmark-corpus/speaker_bank.sha256 \
                --keys /bank/docs/results/benchmark-corpus/speaker_bank_keys.json \
                export --set "$set_name" --producers "$p" --device cuda ${sidecar:+--sidecar-url "$sidecar"}
            ;;
        rust-speakrs)
            [[ -n "$models_dir" ]] || leg_die "rust-speakrs needs --models-dir"
            mkdir -p "$(dirname "$tsv")"
            ((LEG_DRY_RUN)) || "${bank[@]}" recordings --set "$set_name" >"$tsv"
            export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$LEG_REPO/.claude/tmp/cargo-target/bank}"
            # The patched upstream crates, as the engine image builds them (ot-engine-diar refuses
            # a speakrs without the U16 patch): `cargo xtask patched` (engine/xtask/src/patched.rs).
            leg_step "$step_timeout" env -C "$LEG_REPO/engine" cargo --locked xtask patched \
                run --release -p ot-engine-diar --features "$rust_features" --example diar_bank -- export \
                --models-dir "$models_dir" --recordings "$tsv" --bank-root "$OT_SPEAKER_BANK_ROOT" \
                --mode "$([[ "$rust_features" == cpu ]] && echo cpu || echo cuda)" \
                --code-commit "$(git -C "$LEG_REPO" rev-parse HEAD)"
            ;;
    esac
done
# Pin what is new (never an existing line), then prove the bank equals the manifest.
leg_step 5 "${bank[@]}" verify --write-manifest
leg_step 30 "${bank[@]}" verify
echo "commit docs/results/benchmark-corpus/speaker_bank.sha256 and speaker_bank_keys.json alone: docs(benchmark): pin the speaker bank $set_name"
