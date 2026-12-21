#!/bin/bash
# The v0.8.0 Rust engine (`ot-engine`): the only processing path, defined in docker-compose.yml
# and part of every stack. Sourced by opentr.sh, never run on its own; it keeps the engine's
# start-time work out of opentr.sh (whose file-size baseline may only go down).
#
#   engine_configure      every start / reset / rebuild: the card, the secret, the models
#                         directory, and deploy/compose/docker-compose.engine-gpu.yml when the nvidia runtime is
#                         present (never in lite or --cpu, which leave DOCKER_RUNTIME empty).
#   --with-engine-sweep   deploy/compose/dev/docker-compose.engine-operator.yml: mounts engine/config/operator.sweep.toml
#                         (SWEEP-ONLY values, NOT MEASURED). Never automatic.
#   --with-fast-diarization      deploy/compose/dev/docker-compose.engine-fast-diarization.yml: speakrs in its cuda-fast mode through a
#                         one-key operator file (engine/config/operator.fast-diarization.toml). Opt-in; the
#                         default mode is unchanged. `serve` takes one operator file, so it cannot be
#                         combined with --with-engine-sweep.
#
#   ./opentr.sh engine [--fresh <name>] [--dry-run] <ot-engine args...>
#       runs `ot-engine <args>` in the engine container of that deployment (the engine publishes
#       no port); `models pull` and `models lock` run in a one-shot container instead, because
#       the serving container downloads only an install a super admin starts from the model
#       library, and `lock` writes engine/models/manifest.toml.
#
# The v0.8.0 engine foundation design notes; owner decision 2026-12-06 (no Python
# pipeline, no fallback, the engine in every default stack).

# Recorded in a fresh deployment's aux set, so stop/status/destroy address the engine too.
# shellcheck disable=SC2034  # read by opentr.sh's --fresh dispatch, which sources this file
FRESH_ENGINE_SERVICES=(ot-engine)

# The live-session token key pair (issue #69): created next to the internal secret below.
# shellcheck source=scripts/lib/live_keys.sh
source "$(dirname "${BASH_SOURCE[0]}")/live_keys.sh"

ENGINE_SERVICE="ot-engine"
ENGINE_DEFAULT_SECRET="./secrets/ot_engine_internal_secret"
# The chain `./opentr.sh engine` uses for the default deployment: the same dev files `start dev`
# loads (the engine is in the base file). A --fresh deployment replays its own recorded chain.
ENGINE_DEFAULT_CHAIN="-f docker-compose.yml -f deploy/compose/dev/docker-compose.dev.yml"

# A `docker compose` call of opentr.sh that passes no `-f` reads this chain: the base file plus the dev
# file. Compose loaded the dev file by itself while it was the override file at the
# root; under deploy/compose/dev/ (decision D2) it must be named, and the base file alone is not
# a valid project. A call that passes `-f` ignores the variable
# (https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_file), and a
# bare `docker compose` typed outside this script no longer attaches to the dev stack by accident.
export COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml:deploy/compose/dev/docker-compose.dev.yml}"

# 32 random bytes as hex, mode 0600, created only when missing and never printed.
# Usage: engine_ensure_secret <path>
engine_ensure_secret() {
    local file="$1"
    [ -s "$file" ] && return 0
    mkdir -p "$(dirname "$file")"
    (
        umask 077
        head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"$file"
    )
    chmod 600 "$file"
}

# A --fresh deployment gets its own secret, models directory and image tag, under .fresh/<name>/,
# so it shares no writable state with the main stack (a re-pinned service and volume are not
# enough: the secret file and the models directory are host paths). The model sets themselves are
# hash-pinned and immutable, so the stack READS the main cache's sets (ENGINE_SHARED_MODELS_DIR,
# mounted read-only at /models/engine-shared) and keeps everything the engine writes (tune file,
# CUDA kernel cache, the `models verify` marker, licence record) in its own models directory;
# engine_link_shared_models builds that directory.
# Usage: engine_fresh_pin <name>
engine_fresh_pin() {
    local base
    base="${FRESH_OVERLAY_DIR}/$(fresh_sanitize_name "$1")/engine"
    export OT_ENGINE_SECRET_FILE="$base/ot_engine_internal_secret"
    export ENGINE_MODELS_DIR="$base/models"
    export ENGINE_SHARED_MODELS_DIR="${ENGINE_SHARED_MODELS_DIR:-${MODEL_CACHE_DIR:-./models}/engine}"
    export OT_ENGINE_IMAGE="${OT_ENGINE_IMAGE:-opentranscribe-engine:otfresh-$(fresh_sanitize_name "$1")}"
}

# Refuses a card on OT_FORBIDDEN_GPUS (default 0: GPU 0 of this workstation runs unrelated work),
# the same list scripts/bench/run_benchmark.py reads.
engine_check_gpu() {
    local card="$1" forbidden
    for forbidden in $(echo "${OT_FORBIDDEN_GPUS:-0}" | tr ',' ' '); do
        if [ "$card" = "$forbidden" ]; then
            echo "❌ the engine would reserve GPU $card, which is in OT_FORBIDDEN_GPUS (${OT_FORBIDDEN_GPUS:-0})."
            echo "   Pick another card: --gpu-device N, or ENGINE_GPU_DEVICE_ID=N."
            exit 2
        fi
    done
}

# Names the engine's card and the cards it must never open by PCI bus id, which is what the engine
# can prove inside its container (a host index cannot be: NVML there numbers only the cards the
# container was given). The engine reads the identity of the card it opened from the driver and
# refuses a different one. Exports OT_ENGINE__GPU__DECLARED and OT_ENGINE__GPU__FORBIDDEN (a JSON
# list of every OT_FORBIDDEN_GPUS card nvidia-smi lists). The engine forbids no card of its own
# (gpu.forbidden defaults to none), so this is how this host's rule reaches it; a forbidden card
# nvidia-smi does not list is not on this host and needs no entry. A declared card nvidia-smi does
# not list leaves OT_ENGINE__GPU__DECLARED unset (the operator file decides), and without
# nvidia-smi nothing is exported: the container then holds only the reserved card, which
# engine_check_gpu has already checked.
# Usage: engine_export_card_identity <host gpu index>
engine_export_card_identity() {
    local card="$1" listing index bus idx declared="" forbidden="" want
    listing="$(nvidia-smi --query-gpu=index,pci.bus_id --format=csv,noheader 2>/dev/null)" || return 0
    _engine_pci_of() {
        while IFS=, read -r index bus; do
            if [ "${index// /}" = "$1" ]; then
                echo "${bus// /}"; return 0
            fi
        done <<<"$listing"
        return 1
    }
    declared="$(_engine_pci_of "$card")" || declared=""
    for want in $(echo "${OT_FORBIDDEN_GPUS:-0}" | tr ',' ' '); do
        idx="$(_engine_pci_of "$want")" || continue
        forbidden="${forbidden:+$forbidden,}\"$idx\""
    done
    unset -f _engine_pci_of
    [ -z "$declared" ] || export OT_ENGINE__GPU__DECLARED="$declared"
    [ -z "$forbidden" ] || export OT_ENGINE__GPU__FORBIDDEN="[$forbidden]"
}

# Everything the engine needs at start: the card, the secret, the models directory, and the sweep
# file. Runs on every start, reset and rebuild, after add_gpu_overlay (which adds the GPU file).
engine_configure() {
    export ENGINE_GPU_DEVICE_ID="${ENGINE_GPU_DEVICE_ID:-${GPU_DEVICE_ID:-1}}"
    local secret="${OT_ENGINE_SECRET_FILE:-$ENGINE_DEFAULT_SECRET}"
    local models="${ENGINE_MODELS_DIR:-${MODEL_CACHE_DIR:-./models}/engine}"
    export OT_ENGINE_SECRET_FILE="$secret"
    # The live token key pair lives beside the secret (so a --fresh deployment gets its own): the
    # private key mounts into the backend, the public directory into the engine (docker-compose.yml).
    local live_key="${OT_LIVE_KEY_FILE:-$(dirname "$secret")/$LIVE_KEY_FILE_NAME}"
    export OT_LIVE_KEY_FILE="$live_key"
    local live_public_dir
    live_public_dir="$(dirname "$live_key")/$LIVE_PUBLIC_DIR_NAME"
    export OT_LIVE_PUBLIC_KEYS_DIR="$live_public_dir"
    [ -z "${ENGINE_RESERVED_EXTERNAL_MB:-}" ] || export OT_ENGINE__GPU__RESERVED_EXTERNAL_MB="$ENGINE_RESERVED_EXTERNAL_MB"
    if [ "${DOCKER_RUNTIME:-}" = "nvidia" ] && [ -f deploy/compose/docker-compose.engine-gpu.yml ]; then
        engine_check_gpu "$ENGINE_GPU_DEVICE_ID"
        engine_export_card_identity "$ENGINE_GPU_DEVICE_ID"
        echo "⚙️  engine on GPU $ENGINE_GPU_DEVICE_ID (deploy/compose/docker-compose.engine-gpu.yml)"
    else
        echo "⚙️  engine on CPU (cpu profile: no nvidia runtime, --cpu or lite)"
    fi
    if [ -n "${WITH_ENGINE_SWEEP_FLAG:-}" ]; then
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/dev/docker-compose.engine-operator.yml"
        echo "   ⚠️  --with-engine-sweep: serve reads engine/config/operator.sweep.toml — SWEEP-ONLY, NOT MEASURED"
    fi
    if [ -n "${WITH_FAST_DIARIZATION_FLAG:-}" ]; then
        if [ -n "${WITH_ENGINE_SWEEP_FLAG:-}" ]; then
            echo "❌ --with-fast-diarization and --with-engine-sweep each name the engine's one operator file; pick one." >&2
            exit 2
        fi
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/dev/docker-compose.engine-fast-diarization.yml"
        echo "   ⚙️  --with-fast-diarization: speakrs runs in cuda-fast mode (engine/config/operator.fast-diarization.toml)"
    fi
    if [ -z "${DRY_RUN_FLAG:-}" ]; then
        engine_ensure_secret "$secret"
        live_keys_ensure "$live_key" >/dev/null || exit 1
        engine_prepare_models_dir "$models"
        if [ -n "${FRESH_NAME:-}" ]; then
            engine_link_shared_models "$models" "${ENGINE_SHARED_MODELS_DIR:-${MODEL_CACHE_DIR:-./models}/engine}"
        fi
        engine_warn_unprovisioned "$models"
        engine_whisper_slot_class "$models" "${FRESH_NAME:+${ENGINE_SHARED_MODELS_DIR:-${MODEL_CACHE_DIR:-./models}/engine}}"
    fi
}

# The engine's Whisper slot serves the model WHISPER_MODEL names when the engine ships a class for
# it (engine/config/classes/light-*.toml) and its set is verified (engine-provision.json, in the
# models directory or, for a --fresh stack, the shared cache it links), so the chosen model is the
# one that stays loaded, and the only one a CPU engine runs. An operator's own gpu.classes win; a
# class list that leaves the chosen model out is named. Any other model, and a model chosen in the
# settings, runs on demand: the engine holds one Whisper model at a time and gives the slot's back
# while another is in use, so this mapping only decides the model the engine starts with (which a
# 4 GB card and a CPU engine need). A model that is not downloaded is named with its remedy. Identical
# in scripts/lib/engine-overlay.sh and opentranscribe.sh (test_engine_whisper_slot_class.py).
# Usage: engine_whisper_slot_class <host engine models dir> [<host shared models dir>]
engine_whisper_slot_class() {
    local dir="$1" shared="${2:-}" model class="" own marker found=""
    model="${WHISPER_MODEL:-$(read_env_value WHISPER_MODEL)}"
    [ "$model" != large ] || model=large-v3 # the app's alias; no set is called large
    case "$model" in
        "" | large-v3-turbo | turbo) return 0 ;;
        tiny | tiny.en | base | base.en | small | small.en | distil-large-v3) class="light-${model//./-}" ;;
    esac
    for marker in "$dir" ${shared:+"$shared"}; do
        marker="$marker/engine-provision.json"
        if [ -f "$marker" ] && grep -q "\"whisper-$model-native\"" "$marker"; then
            found=1
        fi
    done
    if [ -z "$found" ]; then
        echo "⚠️  WHISPER_MODEL=$model is not downloaded, so every file fails until it is: install it in Settings > Transcription > Model library, or run the model download (./opentranscribe.sh download-models, or scripts/ops/download-models.sh), which fetches whisper-$model-native" >&2
        return 0
    fi
    own="${OT_ENGINE__GPU__CLASSES:-$(read_env_value OT_ENGINE__GPU__CLASSES)}"
    if [ -n "$own" ]; then
        if [ -n "$class" ] && [[ "$own" != *"\"$class\""* ]]; then
            echo "⚠️  OT_ENGINE__GPU__CLASSES=$own leaves WHISPER_MODEL=$model out of the Whisper slot, so it runs beside it: add \"$class\" to the list" >&2
        fi
        return 0
    fi
    [ -n "$class" ] || return 0
    export OT_ENGINE__GPU__CLASSES="[\"$class\"]"
    echo "⚙️  engine Whisper slot: $model (class $class, from WHISPER_MODEL)"
}

# No fallback exists, so an engine without verified models fails every job. Say so at start,
# loudly, with the command that fixes it, instead of letting the first upload discover it. The
# marker must exist AND name at least one verified set. For a --fresh stack the sets come from the
# shared main cache, so the fix is to provision THAT (one download serves every stack).
# Usage: engine_warn_unprovisioned <models dir>
engine_warn_unprovisioned() {
    local dir="$1" shared="${ENGINE_SHARED_MODELS_DIR:-}"
    if [ -f "$dir/engine-provision.json" ] && grep -q '"revision"' "$dir/engine-provision.json"; then
        return 0
    fi
    if [ -n "${FRESH_NAME:-}" ] && [ -n "$shared" ]; then
        echo "⚠️  The engine has no verified models: this --fresh stack reads the model sets of the main cache"
        echo "   ($shared, read-only) and found no verified set there (no engine-provision.json with a set)."
        echo "   It will not become ready (/readyz) and every transcription job will fail until you provision"
        echo "   the main cache once (every stack shares it):"
        echo "     ./scripts/ops/download-models.sh            (pulls, exports and verifies every engine set)"
        echo "   then re-run ./opentr.sh start ... --fresh $FRESH_NAME to pick the verification up."
        return 0
    fi
    echo "⚠️  The engine has no verified models in $dir (no engine-provision.json with a set):"
    echo "   it will not become ready (/readyz) and every transcription job will fail until you run"
    echo "     ./scripts/ops/download-models.sh            (pulls, exports and verifies every engine set)"
    echo "   or ./opentr.sh engine${FRESH_NAME:+ --fresh $FRESH_NAME} models pull --set <set>  then  models verify --set <set>"
}

# Builds a --fresh stack's models directory from the main cache's, without copying a byte of
# weights: every set directory becomes a symlink to the same name under /models/engine-shared (the
# read-only mount of <shared>; dangling on the host, resolved inside the container). Where the stack
# holds a REAL directory of that name (a stack made before linking existed, or a partial copy) and
# the shared one is a directory too, each child it lacks is linked instead (whisper-native/<id>);
# nothing that exists in the stack is replaced. The marker is copied in when the stack has none or
# the main cache's is newer. The licence record is append-only JSONL, so every line the stack lacks
# is appended (a stack's own lines stay, and a new acceptance in the main cache reaches it); tune/
# and cuda-cache/ stay the stack's own.
# Usage: engine_link_shared_models <stack models dir> <shared models dir>
engine_link_shared_models() {
    local dir="$1" shared="$2" entry name child cname
    [ -d "$shared" ] || return 0
    for entry in "$shared"/*; do
        [ -e "$entry" ] || continue
        name="$(basename "$entry")"
        case "$name" in tune | cuda-cache | licences | engine-provision.json) continue ;; esac
        if [ ! -e "$dir/$name" ] && [ ! -L "$dir/$name" ]; then
            ln -s "/models/engine-shared/$name" "$dir/$name"
        elif [ -d "$entry" ] && [ -d "$dir/$name" ] && [ ! -L "$dir/$name" ]; then
            for child in "$entry"/*; do
                [ -e "$child" ] || continue
                cname="$(basename "$child")"
                [ -e "$dir/$name/$cname" ] || [ -L "$dir/$name/$cname" ] ||
                    ln -s "/models/engine-shared/$name/$cname" "$dir/$name/$cname"
            done
        fi
    done
    if [ -f "$shared/engine-provision.json" ] &&
        { [ ! -e "$dir/engine-provision.json" ] || [ "$shared/engine-provision.json" -nt "$dir/engine-provision.json" ]; }; then
        cp "$shared/engine-provision.json" "$dir/engine-provision.json"
    fi
    local log="licences/acceptances.jsonl" line
    if [ -f "$shared/$log" ]; then
        mkdir -p "$dir/licences"
        touch "$dir/$log"
        # A final line without a newline must not fuse with the next appended one.
        [ ! -s "$dir/$log" ] || [ -z "$(tail -c1 "$dir/$log")" ] || echo >>"$dir/$log"
        while IFS= read -r line || [ -n "$line" ]; do
            [ -n "$line" ] || continue
            grep -qxF -- "$line" "$dir/$log" || printf '%s\n' "$line" >>"$dir/$log"
        done <"$shared/$log"
    fi
}

# A restart or recreate of a --fresh stack's engine must see the sets the main cache gained since
# the stack started, so it runs the same link step `start` does. A no-op for the default stack and
# for a restart that leaves the engine alone. Runs in a subshell: engine_fresh_pin exports.
# Usage: engine_relink_for_restart <RESTART_PROJECT: otfresh-<name>, or empty> <services; empty = all>
engine_relink_for_restart() {
    local name="${1#otfresh-}" svcs="$2"
    [ -n "$1" ] || return 0
    case " $svcs " in *" $ENGINE_SERVICE "* | "  ") ;; *) return 0 ;; esac
    (
        FRESH_NAME="$name"
        engine_fresh_pin "$name"
        engine_prepare_models_dir "$ENGINE_MODELS_DIR"
        engine_link_shared_models "$ENGINE_MODELS_DIR" "$ENGINE_SHARED_MODELS_DIR"
    )
}

# The models directory is a host bind mount: create it (and the two directories the engine writes
# under it) as the container user BEFORE compose does, or dockerd creates it root-owned. A fresh
# deployment starts from the live deployment's speakrs tune file when there is one.
# Usage: engine_prepare_models_dir <dir>
engine_prepare_models_dir() {
    local dir="$1"
    mkdir -p "$dir/tune" "$dir/cuda-cache" "$dir/licences"
    if [ -n "${FRESH_NAME:-}" ] && [ ! -e "$dir/tune/speakrs.json" ] &&
        [ -f "${MODEL_CACHE_DIR:-./models}/engine/tune/speakrs.json" ]; then
        cp "${MODEL_CACHE_DIR:-./models}/engine/tune/speakrs.json" "$dir/tune/speakrs.json"
    fi
    local want="${CONTAINER_UID_GID:-1000:999}"
    if [ "$(stat -c '%u' "$dir" 2>/dev/null || echo "${want%%:*}")" != "${want%%:*}" ]; then
        fresh_prepare_owned_dir "$dir" || true
    fi
}

engine_usage() {
    echo "  --with-engine-sweep  - Mount engine/config/operator.sweep.toml into the engine (SWEEP-ONLY, not measured)."
    echo "  --with-fast-diarization     - Run speakrs in its cuda-fast mode (opt-in; the default stays cuda; not with --with-engine-sweep)."
    echo "  engine-tune [--fresh <name>] [--dry-run] [--show-command]  - Write speakrs' CUDA tune file on this card (stop the engine first;"
    echo "                         --dry-run measures without writing, --show-command prints the docker command only)."
    echo "  engine [--fresh <name>] [--dry-run] <args>  - Run ot-engine <args> in the engine container (config print,"
    echo "                         selftest, healthcheck --ready, models list|verify|status); models pull|lock use a one-shot container."
}

# `./opentr.sh engine ...`
engine_run() {
    local fresh_args=() dry="" args=() name=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --fresh)
                fresh_args=(--fresh "${2:-}")
                name="${2:-}"; shift
                [ $# -gt 0 ] && shift
                ;;
            --dry-run)
                dry=1; shift
                ;;
            --)
                shift
                args+=("$@"); break
                ;;
            *)
                args+=("$1"); shift
                ;;
        esac
    done
    if [ ${#args[@]} -eq 0 ]; then
        echo "Usage: ./opentr.sh engine [--fresh <name>] [--dry-run] <ot-engine arguments>   (e.g. selftest, config print --effective)" >&2
        return 2
    fi
    restart_resolve_target ${fresh_args[@]+"${fresh_args[@]}"} || return $?
    local chain="$RESTART_CHAIN"
    if [ -n "$RESTART_PROJECT" ]; then
        engine_fresh_pin "$name"
    else
        chain="$ENGINE_DEFAULT_CHAIN"
    fi
    export ENGINE_GPU_DEVICE_ID="${ENGINE_GPU_DEVICE_ID:-${GPU_DEVICE_ID:-1}}"
    local chain_files action=(exec -T) extra=() tail_args=("${args[@]}")
    read -ra chain_files <<<"$chain"
    case "${args[0]} ${args[1]:-}" in
        "models pull" | "models lock" | "models tune")
            action=(run --rm --no-deps -T -e HF_ENDPOINT -e HF_TOKEN)
            if [ "${args[1]}" = "lock" ]; then
                # lock rewrites the manifest in the working tree, so the one-shot gets that directory.
                extra=(-v "$PWD/engine/models:/manifest")
                tail_args+=(--manifest /manifest/manifest.toml --write)
            fi
            ;;
    esac
    # `exec` takes the command after the service; `ot-engine` is the image's ENTRYPOINT for `run`.
    local cmd=(docker compose "${chain_files[@]}" "${action[@]}" ${extra[@]+"${extra[@]}"} "$ENGINE_SERVICE")
    [ "${action[0]}" = "exec" ] && cmd+=(ot-engine)
    cmd+=("${tail_args[@]}")
    if [ -n "$dry" ]; then
        echo "🔎 DRY RUN — engine command on ${RESTART_LABEL}:"
        echo "   COMPOSE_PROJECT_NAME=${RESTART_PROJECT:-<default>} ${cmd[*]}"
        return 0
    fi
    if [ -n "$RESTART_PROJECT" ]; then
        COMPOSE_PROJECT_NAME="$RESTART_PROJECT" "${cmd[@]}"
    else
        "${cmd[@]}"
    fi
}

# `./opentr.sh engine-tune`: `ot-engine models tune --set diar` in a one-shot container (it needs an
# idle card, so never `exec` into the serving engine). Re-run after a driver or engine upgrade:
# speakrs rejects a tune file whose key (driver release, speakrs version, ...) no longer matches
# (`avencera/speakrs/docs/cuda.md`, Tune files).
engine_tune() {
    local pass=() tune=(models tune --set diar)
    while [ $# -gt 0 ]; do
        case "$1" in
            --fresh)
                pass+=(--fresh "${2:-}"); shift
                [ $# -gt 0 ] && shift
                ;;
            --show-command)
                pass+=(--dry-run); shift
                ;;
            --dry-run)
                tune+=(--dry-run); shift
                ;;
            *)
                echo "engine-tune: unknown argument $1" >&2; return 2
                ;;
        esac
    done
    engine_run ${pass[@]+"${pass[@]}"} -- "${tune[@]}"
}

# `./opentr.sh engine ...` and `./opentr.sh engine-tune ...`: the command word comes first.
engine_dispatch() {
    local command="$1"
    shift
    if [ "$command" = "engine-tune" ]; then engine_tune "$@"; else engine_run "$@"; fi
}
