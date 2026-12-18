#!/usr/bin/env bash
#
# The engine's ignored tests, one command: every `#[ignore]`d test of the `engine-gpu` and
# `engine-models` tiers (scripts/guards/tiers.toml; the list is inventory/engine.md 9b).
#
#   ./scripts/test/run-diarization-gpu-tests.sh [--tier engine-gpu|engine-models]... [--gpu N]
#                                          [--models-dir DIR] [--list] [--dry-run]
#                                          [--smoke] [--parity RUN_DIR DB_CONTAINER]
#
# v0.8.0 runs every model in the Rust engine (`ot-engine`), so there is no Python suite here: each
# step below is one `cargo test ... -- --ignored` with its own verdict, and the run exits
# non-zero when any failed or could not run. No --tier runs both tiers.
#
#   engine-gpu     needs a card (never a forbidden one): the card selection and governor
#                  (real_device), speakrs on CUDA (models_cuda), native Whisper on the card
#                  (registry, concurrency, AlignAtt), the wav2vec2 and GLiNER device paths, the
#                  live streaming path, the Silero GPU probe and the staging buffer.
#   engine-models  CPU only, needs provisioned model files: speakrs on the CPU (models_cpu),
#                  Silero VAD against faster-whisper, the NLTK and spaCy parity goldens.
#   --list                            print every step with its tier and the inputs it needs.
#   --smoke                           scripts/engine/engine-smoke.sh against the running stack: the
#                                     engine is ready, every model set verified, and (GPU
#                                     profile) it holds device memory. Needs a stack.
#   --parity RUN_DIR DB_CONTAINER     the AMI DER/JER gate (`./opentr.sh bench parity --set
#                                     ami_test16 --family diar`) for a FINISHED benchmark run.
#
# Inputs. A step names the environment variables it needs (--list); one that is unset makes the
# step "not run", which fails the run: a tier that did not run in full has not passed. Defaults
# the runner fills in: OT_ENGINE_TEST_MODELS for the speakrs steps from --models-dir, else
# <MODEL_CACHE_DIR>/engine/speakrs/<rev> (the manifest's `diar` set, `./opentr.sh engine models
# pull --set diar`), resolved against the MAIN checkout from a worktree; OT_SPACY_PACKAGE_DIR
# from the backend venv's en_core_web_sm 3.8.0 when it is installed there. The Silero steps read
# OT_SILERO_MODEL_DIR (the directory holding faster-whisper 1.2.1's silero_vad_v6.onnx) and get
# it as their OT_ENGINE_TEST_MODELS. The NLTK steps find punkt_tab themselves (OT_PUNKT_TAB_DIR,
# OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data) and fail loudly without it.
#
# Never GPU 0: it runs unrelated work on this host (OT_FORBIDDEN_GPUS, default 0, also refused).
# The engine's tests forbid no card of their own (unset = none), so the list is passed to them
# explicitly and they refuse those cards too. --gpu defaults to ENGINE_GPU_DEVICE_ID, else 1.
# One GPU run at a time: every GPU step runs with --test-threads=1.
#
# Exit codes: 0 every requested step passed; 1 a step failed or was not run; 2 bad input or a
# refused card; 3 nothing was measured (no nvidia-smi for the GPU tier).
#
# Cargo steps need the engine toolchain and build the speakrs backends: run them through the
# shared heavy-job wrapper on a busy host. CARGO_TARGET_DIR defaults to a directory under
# .claude/tmp/ (never into the tree). The speakrs steps build against the PATCHED upstream crates
# (`cargo xtask patched`, vendored under .claude/tmp/engine-patched), as the image does:
# ot-engine-diar refuses to load a speakrs without the U16 patch.

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/lib/model-cache-dir.sh
source "${PROJECT_ROOT}/scripts/lib/model-cache-dir.sh"

gpu="${ENGINE_GPU_DEVICE_ID:-1}"
models_dir=""
dry_run=0
list=0
tiers=()
smoke=0
parity_run=""
parity_db=""

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }
# shellcheck source=scripts/lib/log.sh
source "$PROJECT_ROOT/scripts/lib/log.sh"
OT_LOG_TAG=run-diarization-gpu-tests.sh
OT_DIE_EXIT=2

while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:?--gpu needs a device index}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:?--models-dir needs a directory}"; shift 2
            ;;
        --tier)
            case "${2:-}" in
                engine-gpu | engine-models) tiers+=("$2") ;;
                *) die "--tier is engine-gpu or engine-models" ;;
            esac
            shift 2
            ;;
        --list)
            list=1
            dry_run=1; shift
            ;;
        --smoke)
            smoke=1; shift
            ;;
        --parity)
            parity_run="${2:?--parity needs RUN_DIR and DB_CONTAINER}"
            parity_db="${3:?--parity needs RUN_DIR and DB_CONTAINER}"
            shift 3
            ;;
        --dry-run)
            dry_run=1; shift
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

[[ "$gpu" =~ ^[0-9]+$ ]] || die "--gpu '$gpu' is not a device index"
IFS=, read -r -a forbidden <<<"${OT_FORBIDDEN_GPUS-0}"
for bad in "${forbidden[@]}"; do
    [[ -n "$bad" && "$gpu" == "$bad" ]] && die "GPU $gpu refused: it runs unrelated work on this host"
done

((${#tiers[@]})) || tiers=(engine-gpu engine-models)
want() { [[ " ${tiers[*]} " == *" $1 "* ]]; }

if ((dry_run == 0)) && want engine-gpu && ! command -v nvidia-smi >/dev/null 2>&1; then
    echo "FAIL: nvidia-smi not found; the GPU legs cannot prove the card, so nothing was measured." >&2
    exit 3
fi

if [[ -z "$models_dir" ]]; then
    cache="$(resolve_model_cache_dir "$PROJECT_ROOT")"
    models_dir="$(compgen -G "${cache}/engine/speakrs/*" | head -n 1 || true)"
fi
[[ -d "$models_dir" ]] && export OT_SPEAKRS_MODEL_DIR="$models_dir"
if [[ -z "${OT_SPACY_PACKAGE_DIR:-}" ]]; then
    spacy_dir="$(compgen -G "${PROJECT_ROOT}/backend/venv/lib/python*/site-packages/en_core_web_sm/en_core_web_sm-3.8.0" | head -n 1 || true)"
    [[ -d "$spacy_dir" ]] && export OT_SPACY_PACKAGE_DIR="$spacy_dir"
fi

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-${PROJECT_ROOT}/.claude/tmp/cargo-target/diarization-gpu}"
# CUDA's default device order is FASTEST_FIRST, not nvidia-smi's: without PCI_BUS_ID the card
# this script names is not the card CUDA opens. The test process sees ONE card, ordinal 0.
gpu_env=(
    CUDA_DEVICE_ORDER=PCI_BUS_ID
    CUDA_VISIBLE_DEVICES="$gpu"
    OT_ENGINE_TEST_GPU_ORDINAL=0
    OT_ENGINE_TEST_GPU_HOST_INDEX="$gpu"
    OT_FORBIDDEN_GPUS="${OT_FORBIDDEN_GPUS-0}"
)
# The CPU tier must not find a card by accident.
cpu_env=(CUDA_VISIBLE_DEVICES=)

failed=()
not_run=()
# run_step <tier> <name> <needs> <env...> -- <command...>
#   needs: comma-separated environment variables the step cannot run without ("" for none).
#   An env entry NAME=@OTHER takes its value from the variable OTHER.
run_step() {
    local tier="$1" name="$2" needs="$3"
    shift 3
    local -a envs=()
    local entry need missing=""
    while (($#)) && [[ "$1" != "--" ]]; do
        entry="$1"
        if [[ "$entry" == *=@* ]]; then
            need="${entry#*=@}"
            entry="${entry%%=@*}=${!need:-}"
        fi
        envs+=("$entry")
        shift
    done
    shift
    want "$tier" || return 0
    if ((list)); then
        printf '%s\t%s\t%s\n' "$tier" "$name" "${needs:--}"
        return 0
    fi
    echo "=== [${tier}] ${name}: ${envs[*]} $*"
    ((dry_run)) && return 0
    IFS=, read -r -a needed <<<"$needs"
    for need in "${needed[@]}"; do
        [[ -n "$need" && -z "${!need:-}" ]] && missing+=" $need"
    done
    if [[ -n "$missing" ]]; then
        echo "NOT RUN: ${name} needs${missing}" >&2
        not_run+=("${name} (needs${missing})")
        return 0
    fi
    if ! (cd "${PROJECT_ROOT}/engine" && env "${envs[@]}" "$@"); then
        failed+=("$name")
    fi
}

patched=(cargo --locked xtask patched)
gpu_tail=(--ignored --test-threads=1)

# --- engine-gpu (21 tests) -----------------------------------------------------------------
run_step engine-gpu "real_device (ot-engine-gpu)" "" "${gpu_env[@]}" -- \
    cargo test -p ot-engine-gpu --test real_device --locked -- --include-ignored --test-threads=1
run_step engine-gpu "models_cuda (ot-engine-diar)" OT_SPEAKRS_MODEL_DIR "${gpu_env[@]}" \
    OT_ENGINE_TEST_MODELS=@OT_SPEAKRS_MODEL_DIR -- \
    "${patched[@]}" test -p ot-engine-diar --features cuda-rtx30 --test models_cuda -- \
    --include-ignored --test-threads=1
run_step engine-gpu "native_registry_gpu (ot-engine-asr)" OT_ENGINE_TEST_WHISPER_DIR,OT_ENGINE_TEST_WHISPER_TOKENIZER \
    "${gpu_env[@]}" -- cargo test --release --locked -p ot-engine-asr --features native-kernels \
    --test native_registry_gpu -- "${gpu_tail[@]}"
run_step engine-gpu "native_concurrency_gpu (ot-engine-asr)" OT_ENGINE_TEST_WHISPER_DIR,OT_ENGINE_TEST_WHISPER_TOKENIZER \
    "${gpu_env[@]}" -- cargo test --release --locked -p ot-engine-asr --features native-kernels \
    --test native_concurrency_gpu -- "${gpu_tail[@]}"
run_step engine-gpu "native_alignatt_gpu (ot-engine-asr)" \
    OT_ENGINE_TEST_WHISPER_DIR,OT_ENGINE_TEST_WHISPER_TOKENIZER,OT_ENGINE_TEST_ALIGNATT_AUDIO \
    "${gpu_env[@]}" -- cargo test --release --locked -p ot-engine-asr --features native-kernels \
    --test native_alignatt_gpu -- "${gpu_tail[@]}"
run_step engine-gpu "device_wav2vec2 (ot-encoder)" OT_ENCODER_W2V_DIR,OT_ENCODER_W2V_CTC_DIR "${gpu_env[@]}" -- \
    cargo test --locked -p ot-encoder --features kernels --test device_wav2vec2 -- "${gpu_tail[@]}"
run_step engine-gpu "gliner_parity gpu (ot-engine-text)" OT_GLINER_REAL_DIR,OT_GLINER_DUMP_DIR "${gpu_env[@]}" -- \
    cargo test --release --locked -p ot-engine-text --features kernels --test gliner_parity -- \
    "${gpu_tail[@]}" gpu::
run_step engine-gpu "live_streaming_gpu (ot-engine-server)" \
    OT_NEMOTRON_DIR,OT_NEMOTRON_STREAM_REF,OT_NEMOTRON35_DIR,OT_NEMOTRON35_STREAM_REF "${gpu_env[@]}" -- \
    "${patched[@]}" test -p ot-engine-server --features parakeet --test live_streaming_gpu -- "${gpu_tail[@]}"
run_step engine-gpu "silero probe (ot-engine-vad)" OT_SILERO_MODEL_DIR,OT_VAD_PROBE_WAVS "${gpu_env[@]}" \
    OT_ENGINE_TEST_MODELS=@OT_SILERO_MODEL_DIR -- \
    cargo test --locked -p ot-engine-vad --features kernels --lib -- "${gpu_tail[@]}" probe::p1_
run_step engine-gpu "staging_gpu (ot-whisper)" "" "${gpu_env[@]}" -- \
    cargo test --locked -p ot-whisper --test staging_gpu -- "${gpu_tail[@]}"

# --- engine-models (23 tests, CPU) ---------------------------------------------------------
run_step engine-models "models_cpu (ot-engine-diar)" OT_SPEAKRS_MODEL_DIR "${cpu_env[@]}" \
    OT_ENGINE_TEST_MODELS=@OT_SPEAKRS_MODEL_DIR -- \
    "${patched[@]}" test -p ot-engine-diar --features cpu --test models_cpu -- --include-ignored
run_step engine-models "silero (ot-engine-vad)" OT_SILERO_MODEL_DIR "${cpu_env[@]}" \
    OT_ENGINE_TEST_MODELS=@OT_SILERO_MODEL_DIR -- \
    cargo test --locked -p ot-engine-vad --test silero -- --ignored silero_matches_faster_whisper
run_step engine-models "silero host parity (ot-engine-vad)" OT_SILERO_MODEL_DIR "${cpu_env[@]}" \
    OT_ENGINE_TEST_MODELS=@OT_SILERO_MODEL_DIR -- \
    cargo test --locked -p ot-engine-vad --lib -- --ignored the_gpu_paths_arithmetic_meets_faster_whisper
run_step engine-models "punkt goldens (ot-engine-assemble)" "" "${cpu_env[@]}" -- \
    cargo test --locked -p ot-engine-assemble --test goldens --test splitting -- --ignored
run_step engine-models "nltk goldens (ot-engine-text)" "" "${cpu_env[@]}" -- \
    cargo test --locked -p ot-engine-text --test lexical_goldens --test sentences_goldens -- --ignored
run_step engine-models "presidio port (ot-engine-text)" "" "${cpu_env[@]}" -- \
    cargo test --locked -p ot-engine-text --test native -- --ignored
run_step engine-models "in-house sets (ot-pii)" "" "${cpu_env[@]}" -- \
    cargo test --release --locked -p ot-pii --test end_to_end -- --ignored in_house_sets_match_presidio_with_ot_spacy
run_step engine-models "spaCy weights (ot-spacy-nn)" OT_SPACY_PACKAGE_DIR "${cpu_env[@]}" -- \
    cargo test --locked -p ot-spacy-nn --test nn -- --ignored --skip earnings21 \
    annotations_and_moves_match_spacy every_layer_matches_thinc every_parameter_matches_the_oracle_hash
run_step engine-models "spaCy package (ot-spacy)" "" "${cpu_env[@]}" -- \
    cargo test --locked -p ot-spacy --test parity --test pipeline -- --ignored \
    the_full_package_reads_every_file the_pipeline_matches_spacy_on_the_in_house_goldens

if ((list)); then
    exit 0
fi

if ((smoke)); then
    echo "=== engine-smoke"
    if ((dry_run == 0)) && ! "${PROJECT_ROOT}/scripts/engine/engine-smoke.sh"; then
        failed+=("engine-smoke")
    fi
fi
if [[ -n "$parity_run" ]]; then
    echo "=== AMI diarization parity"
    if ((dry_run == 0)) && ! (cd "${PROJECT_ROOT}" && ./opentr.sh bench parity --set ami_test16 \
        --family diar --system gpu-gate --run "$parity_run" --db-container "$parity_db"); then
        failed+=("parity")
    fi
fi

if ((${#failed[@]} + ${#not_run[@]})); then
    ((${#failed[@]})) && printf 'FAILED: %s\n' "${failed[@]}" >&2
    ((${#not_run[@]})) && printf 'NOT RUN: %s\n' "${not_run[@]}" >&2
    echo "Engine ignored-test run FAILED (tiers: ${tiers[*]})." >&2
    exit 1
fi
if ((dry_run)); then
    echo "Dry run: nothing executed."
else
    echo "Engine ignored-test run passed (tiers: ${tiers[*]})."
fi
