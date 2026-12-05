#!/bin/bash
# `./opentr.sh start dev --with-engine`: the v0.8.0 Rust engine (`ot-engine`), the engine
# subcommand, and the internal secret. Sourced by opentr.sh, never run on its own. opentr.sh
# keeps what its isolation test scans (the flag table row, the --fresh aux block); the rest of
# this overlay lives here so opentr.sh does not grow (its file-size baseline may only go down).
#
#   --with-engine         docker-compose.engine.yml (+ docker-compose.engine-gpu.yml next to the
#                         GPU overlay). Replaces the diar-native sidecar for the run: both set
#                         DIAR_NATIVE_URL, so passing both flags exits 2.
#   --no-engine           the engine is not loaded (the explicit-off half of the pair; for now
#                         the flag is opt-in, after G1 it becomes the auto-load predicate).
#   --with-engine-sweep   docker-compose.engine-sweep.yml: mounts engine/config/operator.sweep.toml
#                         (SWEEP-ONLY values, NOT MEASURED). Needs --with-engine. Never automatic.
#
#   ./opentr.sh engine [--fresh <name>] [--dry-run] <ot-engine args...>
#       runs `ot-engine <args>` in the engine container of that deployment (the engine publishes
#       no port); `models pull` and `models lock` run in a one-shot container instead, because
#       the serving container never downloads and `lock` writes engine/models/manifest.toml.
#
# Design: docs/design/v080_opt_wave1_plan.md section 8.

# Recorded in a fresh deployment's aux set, so stop/status/destroy address the engine too.
# shellcheck disable=SC2034  # read by opentr.sh's --fresh dispatch, which sources this file
FRESH_ENGINE_SERVICES=(ot-engine)

ENGINE_SERVICE="ot-engine"
ENGINE_DEFAULT_SECRET="./secrets/ot_engine_internal_secret"
# The chain `./opentr.sh engine` uses for the default deployment: the same dev files `start dev`
# loads, plus the engine file. (A --fresh deployment replays its own recorded chain.)
ENGINE_DEFAULT_CHAIN="-f docker-compose.yml -f docker-compose.override.yml -f docker-compose.engine.yml"

# Exits 2 on a flag combination that cannot work, and keeps the sidecar's auto-load from also
# firing: both overlays set DIAR_NATIVE_URL and the later file would win without a word.
engine_resolve_flags() {
  if [ -n "${WITH_ENGINE_FLAG:-}" ] && [ -n "${NO_ENGINE_FLAG:-}" ]; then
    echo "❌ --with-engine and --no-engine contradict each other"
    exit 2
  fi
  if [ -n "${WITH_ENGINE_SWEEP_FLAG:-}" ] && [ -z "${WITH_ENGINE_FLAG:-}" ]; then
    echo "❌ --with-engine-sweep only adds the SWEEP-ONLY operator file to the engine: pass --with-engine too"
    exit 2
  fi
  [ -n "${WITH_ENGINE_FLAG:-}" ] || return 0
  if [ -n "${WITH_DIAR_NATIVE_FLAG:-}" ]; then
    echo "❌ --with-engine and --with-diar-native both set DIAR_NATIVE_URL (the engine serves the sidecar's"
    echo "   routes); the later compose file would win silently. Pick one."
    exit 2
  fi
  NO_DIAR_NATIVE_FLAG="--no-diar-native"
}

# 32 random bytes as hex, mode 0600, created only when missing and never printed.
# Usage: engine_ensure_secret <path>
engine_ensure_secret() {
  local file="$1"
  [ -s "$file" ] && return 0
  mkdir -p "$(dirname "$file")"
  ( umask 077; head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' > "$file" )
  chmod 600 "$file"
}

# A --fresh deployment gets its own secret, models directory and image tag, under .fresh/<name>/,
# so it shares no writable state with the main stack (a re-pinned service and volume are not
# enough: the secret file and the models directory are host paths).
# Usage: engine_fresh_pin <name>
engine_fresh_pin() {
  local base
  base="${FRESH_OVERLAY_DIR}/$(fresh_sanitize_name "$1")/engine"
  export OT_ENGINE_SECRET_FILE="$base/ot_engine_internal_secret"
  export ENGINE_MODELS_DIR="$base/models"
  export OT_ENGINE_IMAGE="${OT_ENGINE_IMAGE:-opentranscribe-engine:otfresh-$(fresh_sanitize_name "$1")}"
}

# Refuses a card on OT_FORBIDDEN_GPUS (default 0: GPU 0 of this workstation runs unrelated work),
# the same list scripts/run_benchmark.py reads.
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
# list, every OT_FORBIDDEN_GPUS card); a card nvidia-smi does not list leaves its variable unset,
# and the engine's own config (the operator file, else forbidden = ["0"]) then decides, failing
# closed in a container.
# Usage: engine_export_card_identity <host gpu index>
engine_export_card_identity() {
  local card="$1" listing index bus idx declared="" forbidden="" missing="" want
  listing="$(nvidia-smi --query-gpu=index,pci.bus_id --format=csv,noheader 2>/dev/null)" || return 0
  _engine_pci_of() {
    while IFS=, read -r index bus; do
      if [ "${index// /}" = "$1" ]; then echo "${bus// /}"; return 0; fi
    done <<< "$listing"
    return 1
  }
  declared="$(_engine_pci_of "$card")" || declared=""
  for want in $(echo "${OT_FORBIDDEN_GPUS:-0}" | tr ',' ' '); do
    idx="$(_engine_pci_of "$want")" || { missing=1; continue; }
    forbidden="${forbidden:+$forbidden,}\"$idx\""
  done
  unset -f _engine_pci_of
  [ -z "$declared" ] || export OT_ENGINE__GPU__DECLARED="$declared"
  [ -n "$missing" ] || [ -z "$forbidden" ] || export OT_ENGINE__GPU__FORBIDDEN="[$forbidden]"
}

# Everything the engine overlay needs at start: the card, the secret, the models directory, and
# the optional GPU and sweep files. Called after add_flag_overlay WITH_ENGINE_FLAG.
engine_configure() {
  [ -n "${WITH_ENGINE_FLAG:-}" ] || return 0
  export ENGINE_GPU_DEVICE_ID="${ENGINE_GPU_DEVICE_ID:-${GPU_DEVICE_ID:-1}}"
  local secret="${OT_ENGINE_SECRET_FILE:-$ENGINE_DEFAULT_SECRET}"
  local models="${ENGINE_MODELS_DIR:-${MODEL_CACHE_DIR:-./models}/engine}"
  export OT_ENGINE_SECRET_FILE="$secret"
  [ -z "${ENGINE_RESERVED_EXTERNAL_MB:-}" ] || export OT_ENGINE__GPU__RESERVED_EXTERNAL_MB="$ENGINE_RESERVED_EXTERNAL_MB"
  if [ "${DOCKER_RUNTIME:-}" = "nvidia" ] && [ -f docker-compose.engine-gpu.yml ]; then
    engine_check_gpu "$ENGINE_GPU_DEVICE_ID"
    engine_export_card_identity "$ENGINE_GPU_DEVICE_ID"
    COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.engine-gpu.yml"
    echo "   engine on GPU $ENGINE_GPU_DEVICE_ID (docker-compose.engine-gpu.yml)"
  else
    echo "   engine on CPU (no nvidia runtime detected: it serves only with the cpu profile's values resolved)"
  fi
  if [ -n "${WITH_ENGINE_SWEEP_FLAG:-}" ]; then
    COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.engine-sweep.yml"
  fi
  if [ -z "${DRY_RUN_FLAG:-}" ]; then
    engine_ensure_secret "$secret"
    engine_prepare_models_dir "$models"
  fi
}

# The models directory is a host bind mount: create it (and the two directories the engine writes
# under it) as the container user BEFORE compose does, or dockerd creates it root-owned. A fresh
# deployment starts from the live deployment's speakrs tune file when there is one.
# Usage: engine_prepare_models_dir <dir>
engine_prepare_models_dir() {
  local dir="$1"
  mkdir -p "$dir/tune" "$dir/cuda-cache"
  if [ -n "${FRESH_NAME:-}" ] && [ ! -e "$dir/tune/speakrs.json" ] \
     && [ -f "${MODEL_CACHE_DIR:-./models}/engine/tune/speakrs.json" ]; then
    cp "${MODEL_CACHE_DIR:-./models}/engine/tune/speakrs.json" "$dir/tune/speakrs.json"
  fi
  local want="${CONTAINER_UID_GID:-1000:999}"
  if [ "$(stat -c '%u' "$dir" 2>/dev/null || echo "${want%%:*}")" != "${want%%:*}" ]; then
    fresh_prepare_diar_native_models_dir "$dir" || true
  fi
}

# The overlay's banner; the card is announced by engine_configure, which knows the runtime.
engine_banner() {
  echo "⚙️  Adding the engine (docker-compose.engine.yml): ot-engine on :8710, no published port"
  echo "   DIAR_NATIVE_URL=http://ot-engine:8710 on the backend and workers; the diar-native sidecar is NOT loaded"
  if [ -n "${WITH_ENGINE_SWEEP_FLAG:-}" ]; then
    echo "   ⚠️  --with-engine-sweep: serve reads engine/config/operator.sweep.toml — SWEEP-ONLY, NOT MEASURED"
  fi
  echo "   Models:  ./opentr.sh engine models pull --set diar   (one-shot container; then models verify)"
  echo "   Ready?   ./opentr.sh engine healthcheck --ready      Self-test: ./opentr.sh engine selftest"
}

engine_usage() {
  echo "  --with-engine        - Start the v0.8.0 Rust engine (ot-engine) and point the workers' DIAR_NATIVE_URL at it."
  echo "                         Replaces the diar-native sidecar (both flags together exit 2). On a GPU host it"
  echo "                         reserves ENGINE_GPU_DEVICE_ID (default GPU_DEVICE_ID, else 1; never 0; --gpu-device"
  echo "                         moves it). Needs its models: ./opentr.sh engine models pull --set diar."
  echo "  --no-engine          - Do not load the engine (the explicit-off half of --with-engine)."
  echo "  --with-engine-sweep  - With --with-engine: mount engine/config/operator.sweep.toml (SWEEP-ONLY, not measured)."
  echo "  engine [--fresh <name>] [--dry-run] <args>  - Run ot-engine <args> in the engine container (config print,"
  echo "                         selftest, healthcheck --ready, models verify|status); models pull|lock use a one-shot container."
}

# `./opentr.sh engine ...`
engine_run() {
  local fresh_args=() dry="" args=() name=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --fresh) fresh_args=(--fresh "${2:-}"); name="${2:-}"; shift; [ $# -gt 0 ] && shift ;;
      --dry-run) dry=1; shift ;;
      *) args+=("$1"); shift ;;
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
  read -ra chain_files <<< "$chain"
  case "${args[0]} ${args[1]:-}" in
    "models pull" | "models lock")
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

# True when this compose project already has an engine container, in any state (the probe
# diar_native_container_present is for the sidecar; the same capture-first form, no pipe).
engine_container_present() {
  local ids
  ids="$(docker ps -a --format '{{.ID}}' \
    --filter "label=com.docker.compose.project=$(ot_compose_project)" \
    --filter "label=com.docker.compose.service=$ENGINE_SERVICE" 2>/dev/null)"
  [ -n "$ids" ]
}

# `rebuild-backend` assembles its own chain: a deployment that has the engine keeps its overlay, or
# the rebuilt workers come back with the default DIAR_NATIVE_URL (the sidecar) and diarization
# silently falls back to in-process PyAnnote. Never starts an engine nobody asked for.
# Usage: engine_rebuild_overlay "$NO_ENGINE_FLAG"   (passed, so the caller visibly uses what it parsed)
engine_rebuild_overlay() {
  [ -z "${1:-}" ] || return 0
  if [ -z "${WITH_ENGINE_FLAG:-}" ] && engine_container_present; then
    WITH_ENGINE_FLAG="auto"
    echo "⚙️  the engine is part of this deployment — keeping its overlay so the workers keep DIAR_NATIVE_URL."
  fi
  engine_resolve_flags
  add_flag_overlay WITH_ENGINE_FLAG
  engine_configure
}
