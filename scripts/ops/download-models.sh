#!/bin/bash
# Exit on error is removed to allow graceful error handling
# set -e  # DO NOT use - the engine and NLTK steps report separately

# OpenTranscribe model provisioning
#
# Usage: ./scripts/ops/download-models.sh [-h|--help] [model_cache_dir]
#        ./scripts/ops/download-models.sh --int8 <models> [model_cache_dir]
#        ./scripts/ops/download-models.sh --describe-int8 <model>
#        ./scripts/ops/download-models.sh --no-streaming-models [model_cache_dir]
#        ./scripts/ops/download-models.sh --describe-streaming
#        ./scripts/ops/download-models.sh --streaming-off-reason
#
# Options:
#   --int8 <models>          also write the INT8 copy of these Whisper models (engine ids, comma
#                            list, or `all`) once their FP16 sets verify; same as
#                            OT_ENGINE_INT8_MODELS. FP16 stays the default: choose INT8 for a model
#                            in Settings > Transcription & Speakers > Model library to serve it.
#   --describe-int8 <model>  print the measured trade of a model's INT8 copy and exit
#   --no-streaming-models    do not install the NVIDIA streaming models for live transcription;
#                            same as OT_ENGINE_STREAMING_MODELS=false
#   --describe-streaming     print their licences, links, download and disk sizes and exit
#   --streaming-off-reason   print why this deployment would not opt them in (nothing: it would) and
#                            exit; the offline package builder asks this
#
# What it provisions, and nothing else (the Rust engine is the only processing path; there is no
# Python speech or ML model to fetch):
#
#   1. The engine's pinned model sets (engine/models/manifest.toml): `ot-engine models list` names
#      them, then one-shot containers of the engine image run `models pull` for each, `models
#      convert` (a set whose upstream publishes only a PyTorch pickle, GLiNER-PII, is written as the
#      manifest's pinned safetensors), `models export-whisper` for each `<model>-native` set (the
#      FP16 export, plus the INT8 one when the engine's built-in `native.weights` is "i8"), and
#      `models verify`, which writes the provisioning marker the engine reads at start. Every set is
#      ungated and pinned by sha256; a re-run skips what is already on disk and verified. On a GPU
#      deployment this includes the NVIDIA streaming models for live sessions, whose licences are
#      accepted for you (scripts/lib/streaming-optin.sh; see --no-streaming-models).
#   2. The NLTK corpora the backend's sentence splitting and keyphrase extraction read (the
#      backend image runs scripts/ops/download-models.py). An air-gapped install cannot fetch them at
#      runtime.
#
# Environment Variables:
#   OT_ENGINE_IMAGE      - the engine image (default: opentranscribe-engine:dev when OT_IMAGE_TAG is
#                          unset and that image exists, else davidamacey/opentranscribe-engine:<tag>)
#   OT_ENGINE_MODELS     - false skips the engine sets (default: provision them)
#   OT_ENGINE_TUNE       - false skips the GPU tuning run that follows them on a CUDA host (default
#                          true), for a card that must not be used now
#   OT_IMAGE_TAG         - the deployment's image tag (also read from .env)
#   DOWNLOADER_IMAGE     - the backend image that runs the NLTK step (default: this deployment's)
#   CONTAINER_UID_GID    - the account the containers run as (default 1000:999)
#   HF_ENDPOINT, HF_TOKEN - forwarded to `models pull` (a Hub mirror, or a private repository)
#   OT_ENGINE_INT8_MODELS - Whisper models whose INT8 copy is also written (see --int8; default none)
#   OT_ENGINE_STREAMING_MODELS - false leaves the NVIDIA streaming models out (also read from .env;
#                          default true)
#   OT_MODEL_PULL_JOBS   - how many engine sets download at once (default 3; 1 downloads one at a time)
#
# Examples:
#   ./scripts/ops/download-models.sh
#   ./scripts/ops/download-models.sh /data/opentranscribe-models
#
# Search embeddings come from the engine (SEARCH_EMBEDDING_PROVIDER=remote); no OpenSearch
# neural model is downloaded.

# print_*, die and the colours: scripts/lib/log.sh and host.sh are release-manifest.txt rows too.
# shellcheck source=scripts/lib/log.sh
. "$(dirname "${BASH_SOURCE[0]}")/../lib/log.sh"
# shellcheck source=scripts/lib/host.sh
. "$(dirname "${BASH_SOURCE[0]}")/../lib/host.sh"
# shellcheck source=scripts/lib/streaming-optin.sh
. "$(dirname "${BASH_SOURCE[0]}")/../lib/streaming-optin.sh"

# Usage text: the header comment from "Usage:" to the end of its block.
usage() { sed -n '/^# Usage:/,/^# neural model is downloaded\./p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

DESCRIBE_INT8=""
DESCRIBE_STREAMING=""
STREAMING_OFF_REASON=""
while [ $# -gt 0 ]; do
    case "$1" in
        -h | --help)
            usage; exit 0
            ;;
        --int8 | --describe-int8)
            if [ -z "${2:-}" ] || [[ "$2" == -* ]]; then
                echo "download-models.sh: $1 needs a value, e.g. $1 whisper-large-v3-turbo" >&2
                exit 2
            fi
            if [ "$1" = "--int8" ]; then OT_ENGINE_INT8_MODELS="$2"; else DESCRIBE_INT8="$2"; fi
            shift 2
            ;;
        --no-streaming-models)
            OT_ENGINE_STREAMING_MODELS=false
            shift
            ;;
        --describe-streaming)
            DESCRIBE_STREAMING=true
            shift
            ;;
        --streaming-off-reason)
            STREAMING_OFF_REASON=true
            shift
            ;;
        -*)
            echo "download-models.sh: unknown option '$1'" >&2
            usage >&2; exit 2
            ;;
        *) break ;;
    esac
done

# Configuration
MODEL_CACHE_DIR="${1:-./models}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# read_env_value comes from scripts/lib/common.sh, the one reader that follows Compose's .env grammar.
# env_reader.py is a dev/CI-only helper that never reaches a standalone install (issue #590/#581);
# common.sh is in release-manifest.txt, so it is always beside this script.
if [ ! -f "$SCRIPT_DIR/../lib/common.sh" ]; then
    echo "scripts/lib/common.sh is missing next to $(basename "${BASH_SOURCE[0]}"); it is part of every release (release-manifest.txt)." >&2
    exit 1
fi
# shellcheck source=scripts/lib/common.sh
. "$SCRIPT_DIR/../lib/common.sh"

# The image that does the downloading MUST be the version this deployment runs.
#
# This was hardcoded to `:latest`, which quietly defeats the point of a pinned
# install: a user on v0.5.0 would fetch models using whatever :latest happened to
# be that day. Model requirements change between releases (v0.5.0 adds the chat
# reranker and the redaction models), so the wrong image downloads the wrong set
# — and for an air-gapped install, "wrong set" means "missing at runtime with no
# network to recover".
#
# Resolution: explicit env > OT_IMAGE_TAG from .env (written by the installer and
# by `opentranscribe.sh update --version`) > latest.
resolve_downloader_image() {
    local tag="${OT_IMAGE_TAG:-}"
    if [ -z "$tag" ] && [ -f "$REPO_ROOT/.env" ]; then
        # read_env_value, not env_reader.py -- this script ships to end users and
        # env_reader.py does not (see the sourcing block above).
        tag=$(read_env_value OT_IMAGE_TAG "$REPO_ROOT/.env")
    fi
    # A deployment sitting in the install dir (not a git clone) keeps .env beside
    # the compose files rather than one level up.
    if [ -z "$tag" ] && [ -f "./.env" ]; then
        # read_env_value, not env_reader.py -- this script ships to end users and
        # env_reader.py does not (see the sourcing block above).
        tag=$(read_env_value OT_IMAGE_TAG ./.env)
    fi
    echo "${DOCKERHUB_USERNAME:-davidamacey}/opentranscribe-backend:${tag:-latest}"
}
DOWNLOADER_IMAGE="${DOWNLOADER_IMAGE:-$(resolve_downloader_image)}"

# Whether the NLTK corpora are actually present, not merely that the directory is.
#
# `download-models.sh` creates `$MODEL_CACHE_DIR/nltk_data` unconditionally and the
# compose files bind-mount it, so `-d` is true on every deployment that has ever
# started — including one that has never fetched a corpus. The tokenizers
# directory is what the app actually loads (`tokenizers/punkt*`), so its emptiness
# is the honest signal.
nltk_data_present() {
    local nltk_dir="$MODEL_CACHE_DIR/nltk_data"
    [ -d "$nltk_dir/tokenizers" ] || return 1
    # `find -quit` stops at the first hit rather than walking the whole tree.
    [ -n "$(find "$nltk_dir/tokenizers" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]
}

# The engine image that does the pulling, resolved like the compose files do (docker-compose.yml:
# opentranscribe-engine:dev, built by `./opentr.sh build`; deploy/compose/docker-compose.prod.yml:
# davidamacey/opentranscribe-engine:<OT_IMAGE_TAG>). Explicit env > .env OT_ENGINE_IMAGE > the
# published image at the deployment's tag when one is pinned > the local dev build when it exists
# > the published :latest.
resolve_engine_image() {
    local image="${OT_ENGINE_IMAGE:-}" tag="${OT_IMAGE_TAG:-}" mode="${DEPLOYMENT_MODE:-}"
    local env_file
    for env_file in "$REPO_ROOT/.env" ./.env; do
        [ -f "$env_file" ] || continue
        [ -n "$image" ] || image=$(read_env_value OT_ENGINE_IMAGE "$env_file")
        [ -n "$tag" ] || tag=$(read_env_value OT_IMAGE_TAG "$env_file")
        [ -n "$mode" ] || mode=$(read_env_value DEPLOYMENT_MODE "$env_file")
    done
    # A lite deployment runs the CPU engine image (deploy/compose/docker-compose.lite.yml), the only one with an
    # arm64 manifest; it pulls the same model sets.
    if [ "$mode" = "lite" ]; then
        image="${OT_ENGINE_LITE_IMAGE:-}"
        echo "${image:-${DOCKERHUB_USERNAME:-davidamacey}/opentranscribe-engine-lite:${tag:-latest}}"
        return 0
    fi
    if [ -z "$image" ] && [ -z "$tag" ] && docker image inspect opentranscribe-engine:dev >/dev/null 2>&1; then
        image="opentranscribe-engine:dev"
    fi
    echo "${image:-${DOCKERHUB_USERNAME:-davidamacey}/opentranscribe-engine:${tag:-latest}}"
}

# Why the NVIDIA streaming models are not opted in here (empty: they are), from the environment or
# the deployment's .env.
streaming_off_reason() {
    ot_streaming_off_reason \
        "$(env_or_dotenv OT_ENGINE_STREAMING_MODELS "${OT_ENGINE_STREAMING_MODELS:-}")" \
        "$(env_or_dotenv DEPLOYMENT_MODE "${DEPLOYMENT_MODE:-}")" \
        "$(env_or_dotenv FORCE_CPU_MODE "${FORCE_CPU_MODE:-}")" \
        "$(env_or_dotenv DETECTED_DEVICE "${DETECTED_DEVICE:-}")"
}

# What the automatic opt-in installs (licences, links, sizes), or why it installs nothing.
describe_streaming_models() {
    local off
    off="$(streaming_off_reason)"
    if [ -n "$off" ]; then
        echo "NVIDIA streaming models for live transcription: not installed automatically ($off)."
        return 0
    fi
    echo "NVIDIA streaming models for live transcription (opted in automatically):"
    ot_streaming_describe "$REPO_ROOT/engine/models/manifest.toml" ||
        echo "  $OT_STREAMING_OPTIN_SETS (sizes unknown: no model manifest in this install)"
    echo "  Opt out: OT_ENGINE_STREAMING_MODELS=false in .env, or --no-streaming-models."
}

# Engine sets under their own licence (a manifest entry with an [acceptance] table, plan D15) are
# optional for the engine. `models list --gated` prints `name<TAB>token<TAB>accepted|pending`; a set
# is pulled when it is already accepted, opted in automatically (the NVIDIA streaming models,
# scripts/lib/streaming-optin.sh), named in OT_ENGINE_OPTIONAL_SETS (comma list, or `all`), or the
# operator answers y on a terminal. The licence is then shown by `ot-engine models pull`, which takes
# `--accept-licence <token>` (the automatic opt-in, or a token listed in OT_ACCEPT_LICENCES, comma
# list of `<licence id>@<12 hex>`) or the typed word `accept` on a terminal; the record goes to
# <models>/engine/licences/. The list is read on fd 3, so the containers keep the script's stdin and
# `-it` reaches the terminal. Prints the names of the sets that were pulled (stdout), progress goes
# to stderr.
pull_licensed_engine_sets() {
    local image="$1" models_dir="$2" name token state pulled=""
    local run=(docker run --rm -u "${CONTAINER_UID_GID:-1000:999}" -v "$models_dir:/models/engine"
        -e "OT_OPERATOR=$(id -un)" -e "OT_OPERATOR_HOST=$(hostname)")
    local tty=() answer method="${OT_LICENCE_METHOD:-download_script}" gated off
    # stderr, not stdout: stdout is captured by the caller (the names of the pulled sets).
    [ -t 0 ] && [ -t 2 ] && tty=(-it)
    gated="$("${run[@]}" "$image" models list --gated)" || return 1
    off="$(streaming_off_reason)"
    while IFS=$'\t' read -r -u 3 name token state _; do
        [ -n "$name" ] || continue
        local chosen=false auto=false
        [ -z "$off" ] && ot_streaming_covered "$name" "$token" && auto=true
        if [ "$state" = accepted ] || [ "$auto" = true ]; then
            chosen=true
        elif [[ ",${OT_ENGINE_OPTIONAL_SETS:-}," == *",$name,"* || "${OT_ENGINE_OPTIONAL_SETS:-}" == all ]]; then
            chosen=true
        elif [ -n "$off" ] && ot_is_streaming_set "$name"; then
            : # opted out, or this engine cannot run it: nothing to ask
        elif [ ${#tty[@]} -gt 0 ] && [ -z "${OPENTRANSCRIBE_UNATTENDED:-}" ]; then
            read -r -p "Download the optional model set '$name' (licence ${token%@*}; you will be shown it)? [y/N] " answer </dev/tty
            [[ "$answer" =~ ^[Yy]$ ]] && chosen=true
        fi
        if [ "$chosen" != true ]; then
            print_info "Optional engine set '$name' not installed (set OT_ENGINE_OPTIONAL_SETS=$name to install it)" >&2
            continue
        fi
        local flag=()
        if [ "$auto" = true ] || [[ ",${OT_ACCEPT_LICENCES:-}," == *",$token,"* ]]; then
            flag=(--accept-licence "$token")
        fi
        [ "$auto" = false ] || print_info "Engine set '$name': opted in automatically under the licence ${token%@*} (opt out: OT_ENGINE_STREAMING_MODELS=false or --no-streaming-models)" >&2
        "${run[@]}" ${tty[@]+"${tty[@]}"} -e HF_ENDPOINT -e HF_TOKEN "$image" models pull --set "$name" \
            --method "${method//_/-}" ${flag[@]+"${flag[@]}"} >&2 || {
                if [ "$auto" = true ]; then
                    print_error "Engine set '$name' could not be pulled: re-run this script, or leave the streaming models out with OT_ENGINE_STREAMING_MODELS=false" >&2
                else
                    print_error "Engine set '$name' needs its licence accepted: rerun on a terminal, or set OT_ACCEPT_LICENCES=$token" >&2
                fi
                return 1
            }
        pulled="$pulled $name"
    done 3<<<"$gated"
    echo "$pulled"
}

# Engine sets that need no licence but are left out of a default install (`models list --optional`:
# models the catalog does not offer yet, e.g. the light Whisper tier until its measurement passes)
# are pulled only when named in OT_ENGINE_OPTIONAL_SETS (comma list, or `all`), the same variable
# the licensed sets use. Prints the names of the sets that were pulled (stdout), progress goes to
# stderr.
pull_optional_engine_sets() {
    local image="$1" models_dir="$2" name listed pulled=""
    local run=(docker run --rm -u "${CONTAINER_UID_GID:-1000:999}" -v "$models_dir:/models/engine")
    listed="$("${run[@]}" "$image" models list --optional)" || return 1
    for name in $listed; do
        if [[ ",${OT_ENGINE_OPTIONAL_SETS:-}," == *",$name,"* || "${OT_ENGINE_OPTIONAL_SETS:-}" == all ]]; then
            "${run[@]}" -e HF_ENDPOINT -e HF_TOKEN "$image" models pull --set "$name" >&2 || return 1
            pulled="$pulled $name"
        else
            print_info "Optional engine set '$name' not installed (set OT_ENGINE_OPTIONAL_SETS=$name to install it)" >&2
        fi
    done
    echo "$pulled"
}

# The measured trade of serving a Whisper model (engine id) from its INT8 copy instead of FP16, or
# "not measured". The same facts as the model library's table
# (backend/app/services/local_models/local_asr_precision.py); tests/unit/local_models/test_download_engine_int8.py keeps them equal.
int8_disclosure() {
    case "$1" in
        whisper-large-v3-turbo)
            echo "measured 2026-12-08 on AMI dev (18 meetings, 94,430 words) with an NVIDIA RTX 3080 Ti:" \
                "word errors +0.18 percentage points (worst recording +0.64), 12% faster, 450 MiB less GPU memory"
            ;;
        *)
            echo "not measured: its accuracy, speed and memory at INT8 have not been measured yet;" \
                "try it on your own recordings before relying on it"
            ;;
    esac
}

# The value of a download setting: the environment value ($2), else the deployment's .env (the installer
# writes OT_ENGINE_OPTIONAL_SETS there, so `./opentranscribe.sh download-models` sees it too).
env_or_dotenv() {
    local key="$1" value="${2:-}" env_file
    for env_file in "$REPO_ROOT/.env" ./.env; do
        [ -n "$value" ] || [ ! -f "$env_file" ] || value=$(read_env_value "$key" "$env_file")
    done
    printf '%s' "$value"
}

# The optional set list ($1) with the set of the Whisper model WHISPER_MODEL names (the environment,
# else .env) added, as setup's add_chosen_whisper_set records it: an install upgraded from a release
# whose installer did not record the set would otherwise never fetch the model every file runs on.
# The default model is in every install and `all` names every set. A name with no such set is
# ignored by the pull, which only pulls sets the engine lists.
with_chosen_whisper_set() {
    local sets="$1" model
    model=$(env_or_dotenv WHISPER_MODEL "${WHISPER_MODEL:-}")
    [ "$model" != large ] || model=large-v3 # the app's alias; no set is called large
    case "$model" in
        "" | large-v3-turbo | turbo) ;;
        *)
            case ",$sets," in
                *,all,* | *",whisper-${model}-native,"*) ;;
                *) sets="${sets:+$sets,}whisper-${model}-native" ;;
            esac
            ;;
    esac
    printf '%s' "$sets"
}

# Writes the INT8 copy of each Whisper model OT_ENGINE_INT8_MODELS (the environment, else .env)
# names (engine ids, or `all`)
# whose `<model>-native` set is among the provisioned sets, printing its trade first. A model whose
# set was not provisioned is skipped with a warning; a failed export fails the step.
# Args: image, the provisioned set names (one word), then the docker run prefix.
export_int8_whisper() {
    local image="$1" sets="$2" wanted set model
    wanted=$(env_or_dotenv OT_ENGINE_INT8_MODELS "${OT_ENGINE_INT8_MODELS:-}")
    shift 2
    [ -n "$wanted" ] || return 0
    local -a native=()
    for set in $sets; do
        case "$set" in *-native) native+=("${set%-native}") ;; esac
    done
    local -a models=()
    if [ "$wanted" = "all" ]; then
        models=(${native[@]+"${native[@]}"})
    else
        IFS=',' read -r -a models <<<"$wanted"
    fi
    for model in ${models[@]+"${models[@]}"}; do
        if [[ " ${native[*]-} " != *" $model "* ]]; then
            print_warning "INT8: '$model' is not a provisioned Whisper model; skipped"
            continue
        fi
        print_info "INT8 copy of $model: $(int8_disclosure "$model")"
        print_info "  FP16 stays the default; choose INT8 for $model in Settings > Transcription & Speakers > Model library"
        if ! "$@" "$image" models export-whisper --model "$model" --dtype i8; then
            print_error "the INT8 copy of $model could not be written (re-run this script)"
            return 1
        fi
    done
}

# Pulls every ungated set of "$2" (one word per set) with the docker run prefix "${@:3}", at most
# OT_MODEL_PULL_JOBS at once (default 3; 1 is the old one-at-a-time loop). `models pull` of one set
# writes only that set's folder, and each progress line names its set, so concurrent pulls neither
# collide nor lose attribution. The first failure stops new pulls, the running ones finish, and every
# set that failed is named. The licensed and optional sets (a licence prompt needs the terminal) and
# `verify` stay serial. Bounded with `wait <pid>` on the oldest job, not `wait -n`: bash 3.2 (macOS) has none.
pull_engine_sets() {
    local image="$1" sets="$2" jobs="${OT_MODEL_PULL_JOBS:-3}" set next=0
    shift 2
    case "$jobs" in
        '' | *[!0-9]* | 0)
            print_warning "OT_MODEL_PULL_JOBS='$jobs' is not a positive number; using 3"
            jobs=3
            ;;
    esac
    local -a pids=() names=() failed=()
    for set in $sets; do
        [ "${#failed[@]}" -eq 0 ] || break
        print_info "Downloading $set (progress below; files already verified are kept)"
        if [ "$jobs" -le 1 ]; then
            "$@" -e HF_ENDPOINT -e HF_TOKEN "$image" models pull --set "$set" || failed+=("$set")
            continue
        fi
        if [ $((${#pids[@]} - next)) -ge "$jobs" ]; then
            wait "${pids[$next]}" || failed+=("${names[$next]}")
            next=$((next + 1))
        fi
        "$@" -e HF_ENDPOINT -e HF_TOKEN "$image" models pull --set "$set" &
        pids+=("$!")
        names+=("$set")
    done
    while [ "$next" -lt "${#pids[@]}" ]; do
        wait "${pids[$next]}" || failed+=("${names[$next]}")
        next=$((next + 1))
    done
    if [ "${#failed[@]}" -gt 0 ]; then
        print_error "engine set(s) failed to download: ${failed[*]} (re-run this script; sets already on disk are kept)"
        return 1
    fi
}

# The engine's pinned model sets, pulled and verified by one-shot containers of the engine image:
# the only code of the engine that touches the network, never run in the serving container. The
# order is pull (every set `models list` names, then the licensed and optional ones asked for),
# convert (a no-op for a set that makes no files), export (each `<model>-native` set into the
# native runtime's layout), verify (re-hash, write the marker). Every set is locked in the
# manifest, so a set that does not verify is a failure.
download_engine_models() {
    local mode="${OT_ENGINE_MODELS:-true}"
    if [ "$mode" = "false" ]; then
        print_warning "OT_ENGINE_MODELS=false: the engine's models are NOT provisioned; it will not become ready"
        return 0
    fi
    local image
    image="$(resolve_engine_image)"
    if ! docker image inspect "$image" >/dev/null 2>&1; then
        print_info "Engine image $image not found locally - pulling it..."
        if ! docker pull "$image" >/dev/null 2>&1; then
            print_error "The engine image $image is not available (build it with ./opentr.sh build, or check the network and OT_IMAGE_TAG)"
            return 1
        fi
    fi
    mkdir -p "$MODEL_CACHE_DIR/engine/tune" "$MODEL_CACHE_DIR/engine/cuda-cache" "$MODEL_CACHE_DIR/engine/licences"
    print_info "Provisioning the engine's pinned models with $image (licence and revision are printed)"
    local models_dir sets set
    models_dir="$(realpath "$MODEL_CACHE_DIR/engine")"
    local run=(docker run --rm -u "${CONTAINER_UID_GID:-1000:999}" -v "$models_dir:/models/engine")
    sets="$("${run[@]}" "$image" models list)" || return 1
    pull_engine_sets "$image" "$sets" "${run[@]}" || return 1
    sets="$sets $(pull_licensed_engine_sets "$image" "$models_dir")" || return 1
    sets="$sets $(pull_optional_engine_sets "$image" "$models_dir")" || return 1
    print_info "Converting the sets that need it"
    for set in $sets; do
        "${run[@]}" "$image" models convert --set "$set" || return 1
    done
    for set in $sets; do
        case "$set" in
            *-native)
                print_info "Converting ${set%-native} for the engine (FP16; progress below)"
                "${run[@]}" "$image" models export-whisper --model "${set%-native}" || return 1
                ;;
        esac
    done
    print_info "Verifying every set (re-hashing the files)"
    local unverified=()
    for set in $sets; do
        "${run[@]}" "$image" models verify --set "$set" || unverified+=("$set")
    done
    if [ "${#unverified[@]}" -gt 0 ]; then
        print_error "engine set(s) did not verify: ${unverified[*]} (the engine will not serve them; re-run this script)"
        return 1
    fi
    export_int8_whisper "$image" "$sets" "${run[@]}" || return 1
    print_info "Engine models ready"
    tune_engine_diar "$image" "$models_dir"
}

# speakrs picks kernels from a tune file that only an explicit tune run writes, and the file is keyed
# to this host's driver (`avencera/speakrs/docs/cuda.md`, Tune files), so it is written here, not shipped.
# Runs on a CUDA host with no file yet unless OT_ENGINE_TUNE=false; the engine refuses a busy card
# itself (exit 5). A failure is a warning: an untuned engine serves with speakrs' recipes and defaults.
tune_engine_diar() {
    local image="$1" models_dir="$2"
    [ "${OT_ENGINE_TUNE:-true}" != "false" ] || return 0
    command -v nvidia-smi >/dev/null 2>&1 || return 0
    [ -f "$models_dir/tune/speakrs.json" ] && return 0
    print_info "Tuning speakrs' CUDA kernels for this card (up to 15 minutes; the card must be idle)"
    if ! timeout 900 docker run --rm --gpus "device=${ENGINE_GPU_DEVICE_ID:-${GPU_DEVICE_ID:-1}}" \
        -u "${CONTAINER_UID_GID:-1000:999}" -v "$models_dir:/models/engine" \
        "$image" models tune --set diar; then
        print_warning "speakrs tuning did not finish; the engine serves untuned. Stop the engine and run ./opentr.sh engine-tune"
    fi
    return 0
}

# The NLTK corpora (punkt_tab, stopwords, ...), fetched by scripts/ops/download-models.py in a
# one-shot container of the backend image: needs no GPU and no token (NLTK's own CDN).
download_nltk_corpora() {
    if nltk_data_present; then
        print_info "NLTK corpora already present in $MODEL_CACHE_DIR/nltk_data"
        return 0
    fi
    print_info "Fetching the NLTK corpora with $DOWNLOADER_IMAGE (~50 MB)"
    mkdir -p "$MODEL_CACHE_DIR/nltk_data"
    if ! docker image inspect "$DOWNLOADER_IMAGE" >/dev/null 2>&1; then
        docker pull "$DOWNLOADER_IMAGE" >/dev/null 2>&1 || {
            print_error "The backend image $DOWNLOADER_IMAGE is not available (check the network and OT_IMAGE_TAG)"
            return 1
        }
    fi
    # NLTK_DATA is passed explicitly and the downloader honours it, so the corpora land in the
    # mounted directory whatever the image's $HOME is.
    docker run --rm \
        -u "${CONTAINER_UID_GID:-1000:999}" \
        -e NLTK_DATA=/nltk_data \
        -v "$(realpath "$MODEL_CACHE_DIR/nltk_data"):/nltk_data" \
        -v "$SCRIPT_DIR/download-models.py:/app/download-models.py:ro" \
        -v "$SCRIPT_DIR/model_download:/app/model_download:ro" \
        "${DOWNLOADER_IMAGE}" \
        python /app/download-models.py
}

show_summary() {
    print_header "Model Provisioning Summary"
    echo -e "${GREEN}✅ Model cache ready!${NC}"
    echo ""
    echo "Cache location: $MODEL_CACHE_DIR"
    echo "Total size: $(get_dir_size "$MODEL_CACHE_DIR")"
    echo "  • Engine models (verified): $(get_dir_size "$MODEL_CACHE_DIR/engine")"
    echo "  • NLTK data: $(get_dir_size "$MODEL_CACHE_DIR/nltk_data")"
    echo ""
    print_info "Models are cached and will be available immediately when Docker starts"
    echo ""
}

#######################
# MAIN
#######################

main() {
    print_header "OpenTranscribe Model Provisioning"
    print_info "Model cache directory: $MODEL_CACHE_DIR"
    print_info "Provisioning: the engine's pinned model sets, and the NLTK corpora"
    print_warning "The engine models are several GB; this may take a while on a slow connection."
    echo ""
    describe_streaming_models
    echo ""

    OT_ENGINE_OPTIONAL_SETS=$(env_or_dotenv OT_ENGINE_OPTIONAL_SETS "${OT_ENGINE_OPTIONAL_SETS:-}")
    OT_ENGINE_OPTIONAL_SETS=$(with_chosen_whisper_set "$OT_ENGINE_OPTIONAL_SETS")
    export OT_ENGINE_OPTIONAL_SETS

    local step_failed=0
    download_engine_models || step_failed=1
    download_nltk_corpora || step_failed=1

    if [ "$step_failed" -eq 0 ]; then
        date -u +"%Y-%m-%dT%H:%M:%SZ" >"$MODEL_CACHE_DIR/.download_complete"
        show_summary
        exit 0
    fi
    print_error "Model provisioning failed"
    echo ""
    print_info "Re-run this script: files already on disk with the pinned hash are kept, so it resumes."
    print_info "Until the engine's models verify (engine-provision.json) it will not become ready."
    exit 1
}

# Run main function
if [ -n "$DESCRIBE_INT8" ]; then
    int8_disclosure "$DESCRIBE_INT8"
    exit 0
fi
if [ -n "$DESCRIBE_STREAMING" ]; then
    describe_streaming_models
    exit 0
fi
if [ -n "$STREAMING_OFF_REASON" ]; then
    streaming_off_reason
    exit 0
fi
main
