#!/bin/bash
#
# NeMo reference dumps for the engine's GPU parity tests, made inside a container.
#
#   ./scripts/engine/nemo-parity-refs.sh fetch-data [--work DIR] [--data-url URL] [--dry-run]
#   ./scripts/engine/nemo-parity-refs.sh setup      [--work DIR] [--scriptrs DIR] [--dry-run]
#   ./scripts/engine/nemo-parity-refs.sh smoke      [--work DIR] [--scriptrs DIR] [--dry-run]
#   ./scripts/engine/nemo-parity-refs.sh run --gpu N [--set p110m|stream-en|stream-35]...
#                                     [--nemo-110m F] [--nemo-stream-en F] [--nemo-stream-35 F]
#                                     [--dump N] [--work DIR] [--scriptrs DIR] [--dry-run]
#   ./scripts/engine/nemo-parity-refs.sh env [--work DIR]
#
# What it makes (the tests that read each are printed by `env` and at the end of `run`):
#   p110m      scriptrs dev-tools/nemo/dump_ref.py --version tdt-ctc-110m: b1 and b8 for the
#              Parakeet TDT-CTC 110M encoder parity (`gpu_110m_encoder_matches_nemo_layer_by_layer`).
#   stream-en  stream_ref.py --model nemotron-en, lookaheads 13 6 1 0 (6 is the engine's
#              live_streaming_gpu test; all four are scriptrs' own streaming tests).
#   stream-35  stream_ref.py --model nemotron-3.5 --lang en-US, lookaheads 13 3.
#
# The NeMo stack is scriptrs' own pinned one (dev-tools/nemo/uv.lock: NeMo 3.0.0, torch
# 2.14.1+cu130), installed by `uv sync --frozen` INSIDE a digest-pinned uv image into a venv under
# the work dir. Nothing is installed on the host. NVIDIA's NGC NeMo container is not used: its
# PyTorch is NVIDIA's own build (26.10: 2.14.0a0) rather than the pinned wheel, and it sets
# TORCH_ALLOW_TF32_CUBLAS_OVERRIDE=1, which turns TF32 back on in cuBLAS while the dumpers need
# FP32 with TF32 off. Docs: scriptrs dev-tools/nemo/README.md; https://docs.astral.sh/uv/guides/integration/docker/;
# https://catalog.ngc.nvidia.com/orgs/nvidia/containers/nemo.
#
# Data: LibriSpeech test-clean from OpenSLR SLR12 (CC BY 4.0), checked against OpenSLR's published
# md5 and a pinned sha256, extracted under the work dir; scripts/lib/librispeech_manifest.py writes
# the manifest.jsonl the dumpers read. The dumpers hard-code /shared/... paths, so the container
# mounts the data, the checkpoints and the outputs at exactly those paths.
#
# GPU: `run` needs an explicit --gpu N (host index, PCI bus order) and refuses any card in
# OT_FORBIDDEN_GPUS (comma-separated, default 0). The container gets `--gpus device=N` and
# CUDA_DEVICE_ORDER=PCI_BUS_ID. fetch-data, setup and smoke use no GPU.
#
# Work dir (default <main checkout>/.claude/tmp/nemo-refs, shared by every worktree):
#   data/librispeech-test-clean/{LibriSpeech/,manifest.jsonl}   data/download/test-clean.tar.gz
#   venv/  home/  models/  refs/parakeet-ref/tdt-ctc-110m/  refs/nemotron-stream-ref/<model>/
# The uv cache defaults to <main checkout>/.claude/tmp/uv-cache (UV_CACHE_DIR overrides).
# Sizes: the archive is 347 MB (about 360 MB extracted); the venv is several GB.
#
# Exit codes: 0 done; 1 a step failed; 2 bad input or a refused card.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# shellcheck source=scripts/lib/model-cache-dir.sh
source "$SCRIPT_DIR/../lib/model-cache-dir.sh"
MAIN_ROOT="$(model_cache_main_root "$PROJECT_ROOT")"

IMAGE="ghcr.io/astral-sh/uv:0.9.30-python3.12-bookworm-slim@sha256:e5b65587bce7de595f299855d7385fe7fca39b8a74baa261ba1b7147afa78e58"
DATA_URL_DEFAULT="https://www.openslr.org/resources/12/test-clean.tar.gz"
DATA_MD5="32fa31d27d2e1cad72775fee3f4849a9"
DATA_SHA256="39fde525e59672dc6d1551919b1478f724438a95aa55f874b576be21967e6c23"
DATA_MOUNT="/shared/datasets/librispeech-test-clean"
NEMO_110M_MOUNT="/shared/models/parakeet-tdt_ctc-110m/parakeet-tdt_ctc-110m.nemo"
NEMO_EN_MOUNT="/shared/models/nemotron-speech-streaming-en-0.6b/nemotron-speech-streaming-en-0.6b.nemo"
NEMO_35_MOUNT="/shared/models/nemotron-3.5-asr-streaming-0.6b/nemotron-3.5-asr-streaming-0.6b.nemo"
ALL_SETS=(p110m stream-en stream-35)

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

# shellcheck source=scripts/lib/log.sh
source "$PROJECT_ROOT/scripts/lib/log.sh"
OT_LOG_TAG=ERROR
OT_DIE_EXIT=2

# Prints one command, shell-quoted, as a dry run shows it.
show() {
    local quoted
    printf -v quoted '%q ' "$@"
    echo "+ ${quoted% }"
}

# Runs a command, or only shows it under --dry-run.
do_cmd() {
    show "$@"
    ((dry_run)) || "$@"
}

# check_gpu N: an index that is not in OT_FORBIDDEN_GPUS.
check_gpu() {
    local gpu="$1" bad forbidden
    [[ "$gpu" =~ ^[0-9]+$ ]] || die "--gpu '$gpu' is not a device index"
    IFS=', ' read -r -a forbidden <<<"${OT_FORBIDDEN_GPUS-0}"
    for bad in "${forbidden[@]}"; do
        [[ -n "$bad" && "$gpu" == "$bad" ]] && die "GPU $gpu refused: it is in OT_FORBIDDEN_GPUS"
    done
    return 0
}

# The docker run prefix shared by every container step; GPU flags only when $1 is a card.
docker_prefix() {
    local gpu="$1"
    DOCKER=(docker run --rm --pull never --label org.opentranscribe.tool=nemo-parity-refs
        --user "$(id -u):$(id -g)"
        -e HOME=/work/home -e UV_CACHE_DIR=/work/uv-cache -e UV_PROJECT_ENVIRONMENT=/work/venv
        -e UV_PYTHON=/usr/local/bin/python3.12 -e UV_PYTHON_DOWNLOADS=never -e UV_LINK_MODE=copy
        -e PYTHONDONTWRITEBYTECODE=1
        -v "$scriptrs/dev-tools/nemo:/work/nemo:ro" -w /work/nemo
        -v "$work/venv:/work/venv" -v "$uv_cache:/work/uv-cache" -v "$work/home:/work/home")
    if [[ -n "$gpu" ]]; then
        DOCKER+=(--gpus "device=$gpu" -e CUDA_DEVICE_ORDER=PCI_BUS_ID -e CUDA_VISIBLE_DEVICES=0)
    fi
}

ensure_dirs() {
    do_cmd mkdir -p "$work/venv" "$work/home" "$uv_cache" "$@"
}

require_scriptrs() {
    [[ -f "$scriptrs/dev-tools/nemo/uv.lock" ]] ||
        die "$scriptrs/dev-tools/nemo/uv.lock not found (--scriptrs, or OT_UPSTREAM_CLONES)"
}

cmd_fetch_data() {
    local download="$work/data/download" target="$work/data/librispeech-test-clean"
    local archive="$download/test-clean.tar.gz"
    if [[ -f "$target/manifest.jsonl" ]] && ((! dry_run)); then
        echo "data present: $target/manifest.jsonl"
        return 0
    fi
    do_cmd mkdir -p "$download"
    if [[ ! -f "$archive" ]] || ((dry_run)); then
        do_cmd curl -fsSL --retry 3 -o "$archive.part" "$data_url"
        do_cmd mv "$archive.part" "$archive"
    fi
    echo "+ verify $archive: md5 $DATA_MD5 (OpenSLR), sha256 $DATA_SHA256"
    if ((! dry_run)); then
        [[ "$(md5sum "$archive" | cut -d' ' -f1)" == "$DATA_MD5" ]] ||
            die "$archive: md5 differs from OpenSLR's published $DATA_MD5" 1
        [[ "$(sha256sum "$archive" | cut -d' ' -f1)" == "$DATA_SHA256" ]] ||
            die "$archive: sha256 differs from the pinned $DATA_SHA256" 1
    fi
    do_cmd rm -rf "$target.partial"
    do_cmd mkdir -p "$target.partial"
    do_cmd tar --no-same-owner --no-same-permissions -xzf "$archive" -C "$target.partial"
    do_cmd python3 -I "$SCRIPT_DIR/../lib/librispeech_manifest.py" --root "$target.partial" \
        --prefix "$DATA_MOUNT" --out "$target.partial/manifest.jsonl"
    do_cmd rm -rf "$target"
    do_cmd mv "$target.partial" "$target"
}

cmd_setup() {
    require_scriptrs
    ensure_dirs
    do_cmd docker pull "$IMAGE"
    docker_prefix ""
    do_cmd "${DOCKER[@]}" "$IMAGE" uv sync --frozen
}

cmd_smoke() {
    require_scriptrs
    docker_prefix ""
    do_cmd "${DOCKER[@]}" "$IMAGE" /work/venv/bin/python -c \
        'import torch, nemo, nemo.collections.asr, safetensors, soundfile; print("nemo", nemo.__version__, "torch", torch.__version__, "cuda build", torch.version.cuda)'
}

# The container steps for one set, after docker_prefix.
set_command() {
    local name="$1" data="$work/data/librispeech-test-clean"
    local common=(-v "$data:$DATA_MOUNT:ro" -v "$work/refs:/refs")
    case "$name" in
        p110m)
            SET_CMD=("${DOCKER[@]}" "${common[@]}" -v "$nemo_110m:$NEMO_110M_MOUNT:ro" "$IMAGE"
                /work/venv/bin/python dump_ref.py --version tdt-ctc-110m
                --out /refs/parakeet-ref/tdt-ctc-110m)
            SET_INPUT="$nemo_110m"
            ;;
        stream-en)
            SET_CMD=("${DOCKER[@]}" "${common[@]}" -v "$nemo_en:$NEMO_EN_MOUNT:ro" "$IMAGE"
                /work/venv/bin/python stream_ref.py --model nemotron-en
                --lookahead 13 --lookahead 6 --lookahead 1 --lookahead 0
                --dump "$dump" --limit "$dump" --out /refs/nemotron-stream-ref)
            SET_INPUT="$nemo_en"
            ;;
        stream-35)
            SET_CMD=("${DOCKER[@]}" "${common[@]}" -v "$nemo_35:$NEMO_35_MOUNT:ro" "$IMAGE"
                /work/venv/bin/python stream_ref.py --model nemotron-3.5 --lang en-US
                --lookahead 13 --lookahead 3
                --dump "$dump" --limit "$dump" --out /refs/nemotron-stream-ref)
            SET_INPUT="$nemo_35"
            ;;
        *) die "unknown --set '$name' (one of: ${ALL_SETS[*]})" ;;
    esac
}

cmd_run() {
    [[ -n "$gpu" ]] || die "run needs an explicit --gpu N"
    check_gpu "$gpu"
    [[ "$dump" =~ ^[1-9][0-9]*$ ]] || die "--dump '$dump' is not a positive count"
    ((${#sets[@]})) || sets=("${ALL_SETS[@]}")
    local name
    for name in "${sets[@]}"; do
        docker_prefix "$gpu"
        set_command "$name"
        if ((! dry_run)); then
            require_scriptrs
            [[ -f "$SET_INPUT" ]] || die "$name: checkpoint $SET_INPUT not found" 2
            [[ -f "$work/data/librispeech-test-clean/manifest.jsonl" ]] ||
                die "no manifest: run '$0 fetch-data' first" 2
            # bin/python links to the container's interpreter, which the host does not have.
            [[ -f "$work/venv/pyvenv.cfg" ]] || die "no venv: run '$0 setup' first" 2
        fi
        ensure_dirs "$work/refs"
        do_cmd "${SET_CMD[@]}"
    done
    cmd_env
}

cmd_env() {
    local stream="$work/refs/nemotron-stream-ref"
    cat <<EOF
# The parity tests read these:
export SCRIPTRS_NEMO_REF=$work/refs/parakeet-ref
export SCRIPTRS_STREAM_REF=$stream
export OT_NEMOTRON_STREAM_REF=$stream/nemotron-en
export OT_NEMOTRON35_STREAM_REF=$stream/nemotron-3.5
EOF
}

main() {
    local command="${1:-}"
    [[ -n "$command" ]] || {
        usage >&2
        exit 2
    }
    shift
    case "$command" in
        -h | --help)
            usage
            exit 0
            ;;
        fetch-data | setup | smoke | run | env) ;;
        *)
            usage >&2
            die "unknown command '$command'"
            ;;
    esac

    dry_run=0 gpu="" dump=4 sets=()
    work="${NEMO_REFS_DIR:-$MAIN_ROOT/.claude/tmp/nemo-refs}"
    scriptrs="${OT_UPSTREAM_CLONES:-$MAIN_ROOT/..}/scriptrs"
    uv_cache="${UV_CACHE_DIR:-$MAIN_ROOT/.claude/tmp/uv-cache}"
    data_url="$DATA_URL_DEFAULT"
    nemo_110m="" nemo_en="" nemo_35=""
    while (($#)); do
        case "$1" in
            --dry-run) dry_run=1 ;;
            -h | --help)
                usage
                exit 0
                ;;
            --gpu | --set | --dump | --work | --scriptrs | --data-url | --nemo-110m | \
                --nemo-stream-en | --nemo-stream-35)
                (($# >= 2)) || die "$1 needs a value"
                case "$1" in
                    --gpu) gpu="$2" ;;
                    --set) sets+=("$2") ;;
                    --dump) dump="$2" ;;
                    --work) work="$2" ;;
                    --scriptrs) scriptrs="$2" ;;
                    --data-url) data_url="$2" ;;
                    --nemo-110m) nemo_110m="$2" ;;
                    --nemo-stream-en) nemo_en="$2" ;;
                    --nemo-stream-35) nemo_35="$2" ;;
                esac
                shift
                ;;
            *) die "unknown argument '$1'" ;;
        esac
        shift
    done
    [[ -n "$gpu" && "$command" != run ]] && die "--gpu only applies to run; $command uses no GPU"
    work="$(realpath -m "$work")"
    scriptrs="$(realpath -m "$scriptrs")"
    uv_cache="$(realpath -m "$uv_cache")"
    nemo_110m="$(realpath -m "${nemo_110m:-$work/models/parakeet-tdt_ctc-110m.nemo}")"
    nemo_en="$(realpath -m "${nemo_en:-$work/models/nemotron-speech-streaming-en-0.6b.nemo}")"
    nemo_35="$(realpath -m "${nemo_35:-$work/models/nemotron-3.5-asr-streaming-0.6b.nemo}")"

    case "$command" in
        fetch-data) cmd_fetch_data ;;
        setup) cmd_setup ;;
        smoke) cmd_smoke ;;
        run) cmd_run ;;
        env) cmd_env ;;
    esac
}

main "$@"
