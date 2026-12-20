#!/bin/bash
# Run Python inside the pinned v0.7.0 backend image: the comparison baseline for every Python-vs-Rust oracle.
#
# Usage: scripts/bench/run-in-v070.sh [options] [--] PYTHON_ARGS...
#
#   --gpu N        one card by nvidia-smi index; refused for GPU 0 and for OT_FORBIDDEN_GPUS. Default: CPU only
#   --net          allow the network (default none; only a model fetch needs it)
#   --ro DIR       also mount DIR read-only at the same path (repeatable)
#   --rw DIR       also mount DIR read-write at the same path (repeatable; the outputs go here)
#   --pytest       use the image plus pytest (wheels fetched once by --prepare, re-verified offline each run)
#   --prepare      download the hash-checked pytest wheels (scripts/bench/v070-oracle/pytest-requirements.txt,
#                  pip hash-checking mode) into the wheelhouse and verify them; runs nothing else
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
# The wheelhouse is OT_V070_WHEELHOUSE or ${XDG_CACHE_HOME:-~/.cache}/opentranscribe/v070-wheelhouse.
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
requirements="$here/v070-oracle/pytest-requirements.txt"
main="$(leg_main_checkout)"
wheelhouse="${OT_V070_WHEELHOUSE:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/v070-wheelhouse}"
pip=("$main/backend/venv/bin/python" -m pip)
# The wheels are pure Python and python imports a wheel (a zip) straight off sys.path, so the pinned image
# needs no derived layer, no pip and no write access: the trust anchor is the hash-checked requirements file
# in the repo (pip hash-checking mode), enforced at download and again, offline, on every --pytest run.
pip_get() { "${pip[@]}" download --require-hashes --no-deps --only-binary :all: -r "$requirements" "$@"; }
wheels_ok() {
    local scratch rc=0
    scratch="$(mktemp -d)"
    pip_get --no-index --find-links "$wheelhouse" -d "$scratch" >/dev/null 2>&1 || rc=1
    rm -rf "$scratch"
    return "$rc"
}
if ((prepare)); then
    mkdir -p "$wheelhouse"
    pip_get -d "$wheelhouse"
    wheels_ok || leg_die "a downloaded wheel does not match $requirements"
    exit 0
fi
pypath=""
if ((with_pytest)); then
    if ((LEG_DRY_RUN == 0)) && ! wheels_ok; then
        echo "run-in-v070: the pytest wheelhouse is missing or does not match its hashes. $0 --prepare" >&2
        exit 3
    fi
    # every pin is a pure-Python py3-none-any wheel, so its file name follows from the pin
    while read -r spec _; do
        [[ "$spec" =~ ^([A-Za-z0-9_.-]+)==([0-9][^[:space:]]*)$ ]] || continue
        pypath+="${pypath:+:}$wheelhouse/${BASH_REMATCH[1]}-${BASH_REMATCH[2]}-py3-none-any.whl"
    done < <(sort "$requirements")
fi
build="the pinned image is the local image id in scripts/bench/v070-oracle/IMAGE"
if ((LEG_DRY_RUN == 0)) && ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "run-in-v070: image $image is not present. $build" >&2
    exit 3
fi

mounts=("$LEG_REPO:ro")
cache="$(resolve_model_cache_dir "$LEG_REPO")"
[[ -d "$cache" || "$LEG_DRY_RUN" == 1 ]] && mounts+=("$cache:ro")
# The git-ignored data (benchmark/, the boundary corpus audio) lives in the main checkout, not in a worktree.
export OT_MAIN_CHECKOUT="$main"
if [[ "$main" != "$LEG_REPO" ]]; then
    for d in "$main/benchmark" "$main/backend/tests/eval/diarization_boundary_corpus"; do
        [[ -d "$d" || "$LEG_DRY_RUN" == 1 ]] && mounts+=("$d:ro")
    done
fi
((with_pytest)) && mounts+=("$wheelhouse:ro")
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
((with_pytest)) && cmd+=(-e "PYTHONPATH=$pypath")
cmd+=("$image" "${pyargs[@]}")

if ((LEG_DRY_RUN)); then
    printf '%q ' "${cmd[@]}"
    echo
    exit 0
fi
exec "${cmd[@]}"
