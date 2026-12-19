#!/bin/bash
# Run Python inside the pinned v0.7.0 backend image: the comparison baseline for every Python-vs-Rust oracle.
#
# Usage: scripts/bench/run-in-v070.sh [options] [--] PYTHON_ARGS...
#
#   --gpu N        one card by nvidia-smi index; refused for GPU 0 and for OT_FORBIDDEN_GPUS. Default: CPU only
#   --net          allow the network (default none; only a model fetch needs it)
#   --ro DIR       also mount DIR read-only at the same path (repeatable)
#   --rw DIR       also mount DIR read-write at the same path (repeatable; the outputs go here)
#   --pytest       use the image plus pytest (built once by --prepare)
#   --prepare      tag the pinned image opentranscribe-v070-ml:<id12> after checking its id, then build the
#                  pytest layer FROM that tag on the default docker builder; runs nothing else
#   --dry-run      print the docker command and run nothing
#   -h, --help
#
# PYTHON_ARGS go to `python` exactly as to an interpreter, so this file works as PARITY_PYTHON, WN_PYTHON
# or `backend/venv/bin/python`'s replacement: `run-in-v070.sh -I scripts/bench/model_parity/oracle_vad.py`.
#
# The container: image pinned in scripts/bench/v070-oracle/IMAGE (override OT_V070_IMAGE), the checkout
# read-only at its own path and the working directory, MODEL_CACHE_DIR read-only, the host uid:gid (never
# root: the image's own appuser 1000:999, whose home holds the packages), all capabilities dropped, no network, CUDA hidden unless --gpu. Every path an oracle reads or
# writes must be the same inside and out, so give outputs with --rw and inputs outside the checkout with
# --ro, or list them in OT_V070_RW / OT_V070_RO (colon-separated). Environment passed through when set:
# HF_HOME HF_HUB_OFFLINE TRANSFORMERS_OFFLINE MODEL_PARITY_WORK OT_SPEAKER_BANK_ROOT OT_BANK_CODE_COMMIT
# OT_BANK_NATIVE_MODELS_DIR OT_MAIN_CHECKOUT (always set) plus the names in OT_V070_ENV (space-separated).
#
# The pinned image is the local image id of the one the baseline-3 v0.7.0 run built: v0.7.0 is not on
# Docker Hub yet, so there is no registry digest to pin. Exit: 0 ok, 2 misuse, 3 image missing.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=wn_oracle/leg-common.sh
source "$here/wn_oracle/leg-common.sh"
# shellcheck source=../lib/model-cache-dir.sh
source "$LEG_REPO/scripts/lib/model-cache-dir.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

gpu="" net=0 with_pytest=0 prepare=0
ro=() rw=()
while (($#)); do
    case "$1" in
        --gpu)
            gpu="${2:-}"; shift 2
            ;;
        --net)
            net=1; shift
            ;;
        --ro)
            ro+=("${2:?--ro needs a directory}"); shift 2
            ;;
        --rw)
            rw+=("${2:?--rw needs a directory}"); shift 2
            ;;
        --pytest)
            with_pytest=1; shift
            ;;
        --prepare)
            prepare=1; shift
            ;;
        --dry-run)
            LEG_DRY_RUN=1; shift
            ;;
        -h | --help)
            usage; exit 0
            ;;
        --)
            shift; break
            ;;
        *) break ;;
    esac
done
if [[ -n "${OT_V070_RO:-}" ]]; then
    IFS=: read -r -a env_ro <<<"$OT_V070_RO"
    ro+=("${env_ro[@]}")
fi
if [[ -n "${OT_V070_RW:-}" ]]; then
    IFS=: read -r -a env_rw <<<"$OT_V070_RW"
    rw+=("${env_rw[@]}")
fi
((prepare)) || (($#)) || {
    usage >&2
    leg_die "name the python arguments (a script, -m module or -c code)"
}
[[ -z "$gpu" ]] || {
    [[ "$gpu" =~ ^[0-9]+$ ]] || leg_die "--gpu takes one card"
    leg_check_gpu "$gpu"
}

image="${OT_V070_IMAGE:-$(tr -d '[:space:]' <"$here/v070-oracle/IMAGE")}"
[[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]] || leg_die "the image must be pinned by sha256 (got '$image')"
ml_tag="opentranscribe-v070-ml:${image:7:12}"
if ((prepare)); then
    # A bare image id is not a valid FROM reference (BuildKit would pull docker.io/library/sha256:...), so the
    # pinned image gets a local tag first, after its id is checked: a tag that moved never becomes the base.
    # The default builder (docker driver) sees local images; a docker-container builder does not
    # (https://docs.docker.com/build/builders/drivers/ and https://docs.docker.com/reference/dockerfile/#from).
    [[ "$(docker image inspect --format '{{.Id}}' "$image" 2>/dev/null)" == "$image" ]] ||
        leg_die "the pinned image $image is not present locally"
    docker tag "$image" "$ml_tag"
    [[ "$(docker image inspect --format '{{.Id}}' "$ml_tag")" == "$image" ]] || leg_die "$ml_tag does not point at the pin"
    exec docker buildx build --builder default --load --build-arg "BASE=$ml_tag" \
        -t "opentranscribe-v070-oracle:${image:7:12}" -f "$here/v070-oracle/Dockerfile" "$here/v070-oracle"
fi
if ((with_pytest)); then
    image="opentranscribe-v070-oracle:${image:7:12}"
    build="$0 --prepare"
else
    build="the pinned image is the local image id in scripts/bench/v070-oracle/IMAGE"
fi
if ((LEG_DRY_RUN == 0)) && ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "run-in-v070: image $image is not present. $build" >&2
    exit 3
fi

mounts=("$LEG_REPO:ro")
cache="$(resolve_model_cache_dir "$LEG_REPO")"
[[ -d "$cache" || "$LEG_DRY_RUN" == 1 ]] && mounts+=("$cache:ro")
# The git-ignored data (benchmark/, the boundary corpus audio) lives in the main checkout, not in a worktree.
main="$(leg_main_checkout)"
export OT_MAIN_CHECKOUT="$main"
if [[ "$main" != "$LEG_REPO" ]]; then
    for d in "$main/benchmark" "$main/backend/tests/eval/diarization_boundary_corpus"; do
        [[ -d "$d" || "$LEG_DRY_RUN" == 1 ]] && mounts+=("$d:ro")
    done
fi
# The licensed speech corpora the oracles score, when this host has them.
[[ -d /mnt/nas/datasets/speech ]] && mounts+=("/mnt/nas/datasets/speech:ro")
for d in "${ro[@]}"; do mounts+=("$(realpath -m -- "$d"):ro"); done
for d in "${rw[@]}"; do mounts+=("$(realpath -m -- "$d"):rw"); done

cmd=(docker run --rm -i --network "$([[ $net == 1 ]] && echo bridge || echo none)"
    --user 1000:999 --cap-drop ALL --security-opt no-new-privileges
    -w "$LEG_REPO" -e HOME=/home/appuser --tmpfs /tmp --entrypoint python)
for m in "${mounts[@]}"; do
    dir="${m%:*}"
    [[ -d "$dir" || "$LEG_DRY_RUN" == 1 ]] || leg_die "'$dir' does not exist (a bind mount would create it as root)"
    cmd+=(-v "$dir:$dir:${m##*:}")
done
if [[ -n "$gpu" ]]; then
    cmd+=(--gpus "device=$gpu" -e CUDA_DEVICE_ORDER=PCI_BUS_ID)
else
    cmd+=(-e CUDA_VISIBLE_DEVICES=)
fi
[[ -n "${HF_HOME:-}" || ! -d "$cache" ]] || export HF_HOME="$cache/huggingface"
for name in HF_HOME HF_HUB_OFFLINE TRANSFORMERS_OFFLINE MODEL_PARITY_WORK OT_SPEAKER_BANK_ROOT \
    OT_BANK_CODE_COMMIT OT_BANK_NATIVE_MODELS_DIR OT_MAIN_CHECKOUT ${OT_V070_ENV:-}; do
    [[ -z "${!name:-}" ]] || cmd+=(-e "$name=${!name}")
done
# The image installs every package in appuser's USER site (/home/appuser/.local), and python's -I implies
# -E -P -s: -s drops that site, so nothing would import. Rewrite a leading -I to -P (safe path: the script
# directory and the cwd stay off sys.path, as -I intended) and keep the user site.
pyargs=()
leading=1
for a in "$@"; do
    if ((leading)) && [[ "$a" == -I ]]; then a=-P; fi
    [[ "$a" == -* ]] || leading=0
    pyargs+=("$a")
done
cmd+=("$image" "${pyargs[@]}")

if ((LEG_DRY_RUN)); then
    printf '%q ' "${cmd[@]}"
    echo
    exit 0
fi
exec "${cmd[@]}"
