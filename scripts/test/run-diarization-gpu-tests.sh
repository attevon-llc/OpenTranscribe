#!/usr/bin/env bash
#
# The engine's diarization gate on real hardware: the engine's own GPU tests, one command.
#
#   ./scripts/test/run-diarization-gpu-tests.sh [--gpu N] [--models-dir DIR] [--dry-run]
#                                          [--smoke] [--parity RUN_DIR DB_CONTAINER]
#
# v0.8.0 diarizes in the Rust engine (`ot-engine`); there is no Python diarizer to test, so this
# no longer builds a test image or runs pytest. It runs the engine's `#[ignore]`d real-hardware
# tests, each its own verdict, and exits non-zero when any failed:
#
#   1. real_device  (ot-engine-gpu)   the card selection (PCI bus id, UUID, never a forbidden card),
#                                     NVML sampling, the pinned pool and the memory governor.
#   2. models_cuda  (ot-engine-diar)  the real speakrs model files diarize the fox fixture on the
#                                     card, the separate Embed agrees with the inline centroid,
#                                     and the backend's smoke run passes.
#   3. models_cpu   (ot-engine-diar)  the same scenarios on the CPU (the lite shape).
#   --smoke                           scripts/engine/engine-smoke.sh against the running stack: the
#                                     engine is ready, every model set verified, and (GPU
#                                     profile) it holds device memory. Needs a stack.
#   --parity RUN_DIR DB_CONTAINER     the AMI DER/JER gate (`./opentr.sh bench parity --set
#                                     ami_test16 --family diar`) for a FINISHED benchmark run.
#
# Never GPU 0: it runs unrelated work on this host (OT_FORBIDDEN_GPUS, default 0, also refused).
# The engine's tests forbid no card of their own (unset = none), so the list is passed to them
# explicitly and they refuse those cards too.
# --gpu defaults to ENGINE_GPU_DEVICE_ID, else 1. Models: <MODEL_CACHE_DIR>/engine/speakrs/<rev>
# (the manifest's `diar` set, provisioned by `./opentr.sh engine models pull --set diar`), resolved
# against the MAIN checkout from a worktree like every other launcher.
#
# Exit codes: 0 every requested step passed; 1 a step failed; 2 bad input or a refused card;
# 3 nothing was measured (no models directory, no nvidia-smi).
#
# Cargo steps need the engine toolchain and build the speakrs backends: run them through the
# shared heavy-job wrapper on a busy host. CARGO_TARGET_DIR defaults to a directory under
# .claude/tmp/ (never into the tree). The model steps build against the PATCHED upstream crates
# (scripts/lib/engine-patched-cargo.sh, vendored under .claude/tmp/engine-patched), as the image
# does: ot-engine-diar refuses to load a speakrs without the U16 patch.

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/lib/model-cache-dir.sh
source "${PROJECT_ROOT}/scripts/lib/model-cache-dir.sh"

gpu="${ENGINE_GPU_DEVICE_ID:-1}"
models_dir=""
dry_run=0
smoke=0
parity_run=""
parity_db=""

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }
die() {
    echo "run-diarization-gpu-tests.sh: $*" >&2
    exit 2
}

while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:?--gpu needs a device index}"; shift 2
            ;;
        --models-dir)
            models_dir="${2:?--models-dir needs a directory}"; shift 2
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

if ((dry_run == 0)) && ! command -v nvidia-smi >/dev/null 2>&1; then
    echo "FAIL: nvidia-smi not found; the GPU legs cannot prove the card, so nothing was measured." >&2
    exit 3
fi

if [[ -z "$models_dir" ]]; then
    cache="$(resolve_model_cache_dir "$PROJECT_ROOT")"
    models_dir="$(compgen -G "${cache}/engine/speakrs/*" | head -n 1 || true)"
fi
if ((dry_run == 0)) && [[ ! -d "$models_dir" ]]; then
    echo "FAIL: no speakrs model directory (looked under \${MODEL_CACHE_DIR}/engine/speakrs/)." >&2
    echo "      Provision it with './opentr.sh engine models pull --set diar' or pass --models-dir." >&2
    exit 3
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

failed=()
step() { # step <name> <env...> -- <command...>
    local name="$1"
    shift
    local -a envs=()
    while (($#)) && [[ "$1" != "--" ]]; do
        envs+=("$1")
        shift
    done
    shift
    echo "=== ${name}: ${envs[*]} $*"
    if ((dry_run)); then
        return 0
    fi
    if ! (cd "${PROJECT_ROOT}/engine" && env "${envs[@]}" "$@"); then
        failed+=("$name")
    fi
}

step "real_device (ot-engine-gpu)" "${gpu_env[@]}" -- \
    cargo test -p ot-engine-gpu --test real_device --locked -- --include-ignored --test-threads=1
patched=("${PROJECT_ROOT}/scripts/lib/engine-patched-cargo.sh" "${PROJECT_ROOT}/engine"
    "${PROJECT_ROOT}/.claude/tmp/engine-patched")
step "models_cuda (ot-engine-diar)" "${gpu_env[@]}" OT_ENGINE_TEST_MODELS="$models_dir" -- \
    "${patched[@]}" test -p ot-engine-diar --features cuda-rtx30 --test models_cuda -- \
    --include-ignored --test-threads=1
step "models_cpu (ot-engine-diar)" OT_ENGINE_TEST_MODELS="$models_dir" -- \
    "${patched[@]}" test -p ot-engine-diar --features cpu --test models_cpu -- --include-ignored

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

if ((${#failed[@]})); then
    echo "Engine diarization gate FAILED: ${failed[*]}" >&2
    exit 1
fi
if ((dry_run)); then
    echo "Dry run: nothing executed."
else
    echo "Engine diarization gate passed."
fi
