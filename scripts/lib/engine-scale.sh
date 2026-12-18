#!/bin/bash
# --gpu-scale: one engine per listed card. Sourced by opentr.sh, never run on its own; it keeps
# the scale-out logic out of opentr.sh (whose file-size baseline may only go down).
#
#   engine_scale_configure   with --gpu-scale, on start and reset, BEFORE engine_configure:
#       reads the cards, makes the first one the `ot-engine` card (ENGINE_GPU_DEVICE_ID), turns on
#       one slot of deploy/compose/docker-compose.engine-scale.yml (`ot-engine-b`, -c, -d) per further card,
#       and loads deploy/compose/docker-compose.gpu-scale.yml, whose queue worker feeds every engine.
#
# Cards: ENGINE_GPU_DEVICE_IDS, host indexes as nvidia-smi numbers them, comma-separated
# ("1,2"). Unset: ENGINE_GPU_DEVICE_ID then GPU_SCALE_DEVICE_ID (default 1 and 2), the same
# two cards --gpu-scale named before. A card in OT_FORBIDDEN_GPUS is refused (engine_check_gpu),
# as is a list longer than the overlay's slots or a host without the nvidia runtime.
#
# The engines advertise themselves in the fleet registry and the backend routes across them
# (deploy/compose/docker-compose.engine-scale.yml has the detail). The queue worker's concurrency is the number
# of jobs it hands to the engines at once, so unless GPU_SCALE_WORKERS is set it becomes
# engines x OT_ENGINE_MAX_INFLIGHT (deploy/compose/docker-compose.gpu-scale.yml's per-engine default).

ENGINE_SCALE_FILE="deploy/compose/docker-compose.engine-scale.yml"
# The engines after the first, in slot order; their service and profile share the name.
ENGINE_SCALE_SLOTS=(b c d)

# The cards to run engines on, one per line, de-duplicated, in the order given.
# Usage: engine_scale_cards
engine_scale_cards() {
    local list="${ENGINE_GPU_DEVICE_IDS:-${ENGINE_GPU_DEVICE_ID:-${GPU_DEVICE_ID:-1}},${GPU_SCALE_DEVICE_ID:-2}}"
    local card seen=" "
    for card in $(echo "$list" | tr ',' ' '); do
        case "$seen" in *" $card "*) continue ;; esac
        seen="$seen$card "
        echo "$card"
    done
}

# PCI bus id of a host card, or nothing; engine_export_card_identity's lookup, without touching
# the first engine's exported identity.
# Usage: engine_scale_declared <host gpu index>
engine_scale_declared() {
    (
        unset OT_ENGINE__GPU__DECLARED
        engine_export_card_identity "$1"
        printf '%s' "${OT_ENGINE__GPU__DECLARED:-}"
    )
}

engine_scale_configure() {
    [ -n "${GPU_SCALE_FLAG:-}" ] || return 0
    if [ "${DOCKER_RUNTIME:-}" != "nvidia" ] && [ -z "${DRY_RUN_FLAG:-}" ]; then
        echo "❌ --gpu-scale runs one engine per GPU and needs the NVIDIA container runtime"
        exit 2
    fi
    local cards=() card slot i upper
    mapfile -t cards < <(engine_scale_cards)
    for card in "${cards[@]}"; do
        if ! [[ "$card" =~ ^[0-9]+$ ]]; then
            echo "❌ ENGINE_GPU_DEVICE_IDS lists '$card'; expected host GPU indexes such as 1,2"
            exit 2
        fi
        engine_check_gpu "$card"
    done
    if [ "${#cards[@]}" -gt $((${#ENGINE_SCALE_SLOTS[@]} + 1)) ]; then
        echo "❌ --gpu-scale runs at most $((${#ENGINE_SCALE_SLOTS[@]} + 1)) engines; ENGINE_GPU_DEVICE_IDS lists ${#cards[@]}"
        exit 2
    fi
    export ENGINE_GPU_DEVICE_ID="${cards[0]}"
    # opentr.sh has already exported COMPOSE_PROFILES=gpu-scale for --gpu-scale.
    local profiles="${COMPOSE_PROFILES:-gpu-scale}"
    echo "🎯 One engine per card (deploy/compose/docker-compose.engine-scale.yml): ot-engine on GPU ${cards[0]}"
    for ((i = 1; i < ${#cards[@]}; i++)); do
        slot="${ENGINE_SCALE_SLOTS[$((i - 1))]}"
        upper="$(echo "$slot" | tr '[:lower:]' '[:upper:]')"
        export "ENGINE_GPU_${upper}_DEVICE_ID=${cards[$i]}"
        export "ENGINE_GPU_${upper}_DECLARED=$(engine_scale_declared "${cards[$i]}")"
        profiles="$profiles,ot-engine-$slot"
        echo "   ot-engine-$slot on GPU ${cards[$i]}"
    done
    export COMPOSE_PROFILES="$profiles"
    # The admin GPU panel reports one card per engine, in engine order (backend/app/tasks/system/utility.py).
    ENGINE_GPU_CARDS="$(
        IFS=,
        echo "${cards[*]}"
    )"
    export ENGINE_GPU_CARDS
    export GPU_SCALE_WORKERS="${GPU_SCALE_WORKERS:-$((${#cards[@]} * ${OT_ENGINE_MAX_INFLIGHT:-2}))}"
    # Every slot runs the first engine's image: deploy/compose/docker-compose.prod.yml names it for `ot-engine`
    # only, and a slot extends the base service, so a prod stack pins it here once for all.
    if [ "${ENVIRONMENT:-dev}" = "prod" ]; then
        export OT_ENGINE_IMAGE="${OT_ENGINE_IMAGE:-davidamacey/opentranscribe-engine:${OT_IMAGE_TAG:-latest}}"
    fi
    COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.gpu-scale.yml -f $ENGINE_SCALE_FILE"
    echo "   queue workers feeding them: $GPU_SCALE_WORKERS (deploy/compose/docker-compose.gpu-scale.yml)"
}
