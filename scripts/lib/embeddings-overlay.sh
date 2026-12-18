#!/bin/bash
# `./opentr.sh start dev --with-embeddings[=<slots>]`: the optional TEI embedding servers, one
# container per embedding model (deploy/compose/services/docker-compose.embeddings.yml; docs-site/docs/operations/embeddings-server.md).
# Sourced by opentr.sh, never run on its own. opentr.sh keeps the dispatch the isolation test
# scans (the flag->file table row, the --fresh aux block, the ports preflight); everything else
# about this overlay lives here so opentr.sh does not grow.
#
# Flag grammar: --with-embeddings            slot a, CPU
#               --with-embeddings=a,b:gpu    a slot list; `<slot>` follows EMBEDDINGS_<S>_PLACEMENT
#                                            (default cpu), `<slot>:cpu|gpu` overrides it
#               --with-embeddings=gpu        shorthand for a:gpu
# The search phase 2 design notes.

EMBEDDINGS_ALL_SLOTS="a b c"
# Estimates until M-SM0 measures them; override per slot with EMBEDDINGS_<S>_RAM_MB / _VRAM_MB.
EMBEDDINGS_DEFAULT_RAM_MB=1024
EMBEDDINGS_DEFAULT_VRAM_MB=800
EMBEDDINGS_CONTAINER_OVERHEAD_MB=256 # per CPU container, on top of the model
EMBEDDINGS_CUDA_CONTEXT_MB=400       # per GPU container, on top of the weights

# Services the overlay defines; re-pinned into the fresh project like the engine's (lib/engine-overlay.sh). The host ports
# take the --fresh offset. EMBEDDINGS_GPU_DEVICE_ID is deliberately NOT offset: a port offset
# must never renumber a GPU.
# shellcheck disable=SC2034  # the arrays are read by opentr.sh's --fresh dispatch, which sources this file
FRESH_EMBEDDINGS_SERVICES=(text-embeddings-a text-embeddings-b text-embeddings-c)
# shellcheck disable=SC2034  # see above
FRESH_EMBEDDINGS_PORT_VARS=(
    "EMBEDDINGS_A_PORT=5191" # TEI slot a → :8080
    "EMBEDDINGS_B_PORT=5192" # TEI slot b → :8080
    "EMBEDDINGS_C_PORT=5193" # TEI slot c → :8080
)
# shellcheck disable=SC2034  # see above
FRESH_EMBEDDINGS_GPU_OVERLAYS=(
    deploy/compose/services/docker-compose.embeddings-gpu-a.yml
    deploy/compose/services/docker-compose.embeddings-gpu-b.yml
    deploy/compose/services/docker-compose.embeddings-gpu-c.yml
)

# Value of EMBEDDINGS_<SLOT>_<NAME>, or the default.   Usage: _emb_var <slot> <NAME> [default]
_emb_var() {
    local ref="EMBEDDINGS_${1^^}_$2"
    printf '%s' "${!ref:-${3:-}}"
}

# Usage: embeddings_parse_flag <--with-embeddings|--with-embeddings=<spec>>; non-zero on a bad value.
embeddings_parse_flag() {
    local spec="" token slot placement
    EMBEDDINGS_SLOTS=""
    EMBEDDINGS_GPU_SLOTS=""
    case "$1" in
        --with-embeddings) spec="a" ;;
        --with-embeddings=?*) spec="${1#--with-embeddings=}" ;;
        *)
            echo "❌ --with-embeddings takes no value or a slot list such as =a,b:gpu (got '$1')"; return 1
            ;;
    esac
    WITH_EMBEDDINGS_FLAG="--with-embeddings"
    local IFS=','
    for token in $spec; do
        [ "$token" = "gpu" ] && token="a:gpu"
        slot="${token%%:*}"
        placement="${token#*:}"
        [ "$placement" = "$token" ] && placement="$(_emb_var "$slot" PLACEMENT cpu)"
        case " $EMBEDDINGS_ALL_SLOTS " in
            *" $slot "*) ;;
            *)
                echo "❌ --with-embeddings: unknown slot '$slot' (slots: $EMBEDDINGS_ALL_SLOTS)"; return 1
                ;;
        esac
        case "$placement" in
            cpu | gpu) ;;
            *)
                echo "❌ --with-embeddings: placement of slot $slot must be cpu or gpu (got '$placement')"; return 1
                ;;
        esac
        case " $EMBEDDINGS_SLOTS " in
            *" $slot "*)
                echo "❌ --with-embeddings: slot $slot named twice"; return 1
                ;;
        esac
        EMBEDDINGS_SLOTS="${EMBEDDINGS_SLOTS:+$EMBEDDINGS_SLOTS }$slot"
        if [ "$placement" = "gpu" ]; then
            EMBEDDINGS_GPU_SLOTS="${EMBEDDINGS_GPU_SLOTS:+$EMBEDDINGS_GPU_SLOTS }$slot"
        fi
    done
}

# Models are pinned by commit sha (a sha is what lets TEI start offline); slot c has no default model.
# Usage: embeddings_validate_slots   (reads EMBEDDINGS_SLOTS; prints and returns 1 on the first problem)
embeddings_validate_slots() {
    local slot rev model
    for slot in $EMBEDDINGS_SLOTS; do
        model="$(_emb_var "$slot" MODEL_ID "$(embeddings_default "$slot" MODEL_ID)")"
        rev="$(_emb_var "$slot" REVISION "$(embeddings_default "$slot" REVISION)")"
        if [ -z "$model" ]; then
            echo "❌ embeddings slot $slot has no default model: set EMBEDDINGS_${slot^^}_MODEL_ID and _REVISION"
            return 1
        fi
        if ! [[ "$rev" =~ ^[0-9a-f]{40}$ ]]; then
            echo "❌ EMBEDDINGS_${slot^^}_REVISION must be a 40-hex commit sha (got '$rev'); a branch or tag can move"
            return 1
        fi
    done
}

# The defaults baked into deploy/compose/services/docker-compose.embeddings.yml, for the checks above.
embeddings_default() {
    case "$1:$2" in
        a:MODEL_ID) echo "sentence-transformers/all-MiniLM-L6-v2" ;;
        a:REVISION) echo "1110a243fdf4706b3f48f1d95db1a4f5529b4d41" ;;
        b:MODEL_ID) echo "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2" ;;
        b:REVISION) echo "e8f8c211226b894fcb81acc59f3b34ba3efd5f42" ;;
    esac
}

# Plan section 10.6: CPU slots sum (RAM + overhead) against EMBEDDINGS_RAM_BUDGET_MB (default
# 4096); GPU slots sum (VRAM + CUDA context) against EMBEDDINGS_GPU_BUDGET_MB (default 1200: one
# small model beside the engine on a 12 GB card). The GPU budget must equal the engine profile's
# gpu.reserved_external_mb for the same card. Never GPU 0 (unrelated work runs there).
# Usage: embeddings_budget_check   (reads EMBEDDINGS_SLOTS / EMBEDDINGS_GPU_SLOTS; 1 = refused)
embeddings_budget_check() {
    local slot ram=0 vram=0 ram_budget gpu_budget
    ram_budget="${EMBEDDINGS_RAM_BUDGET_MB:-4096}"
    gpu_budget="${EMBEDDINGS_GPU_BUDGET_MB:-1200}"
    for slot in $EMBEDDINGS_SLOTS; do
        case " $EMBEDDINGS_GPU_SLOTS " in
            *" $slot "*)
                vram=$((vram + $(_emb_var "$slot" VRAM_MB "$EMBEDDINGS_DEFAULT_VRAM_MB") + EMBEDDINGS_CUDA_CONTEXT_MB))
                ;;
            *)
                ram=$((ram + $(_emb_var "$slot" RAM_MB "$EMBEDDINGS_DEFAULT_RAM_MB") + EMBEDDINGS_CONTAINER_OVERHEAD_MB))
                ;;
        esac
    done
    if [ "$ram" -gt "$ram_budget" ]; then
        echo "❌ embeddings CPU slots need ~${ram} MB RAM, over EMBEDDINGS_RAM_BUDGET_MB=${ram_budget}"
        return 1
    fi
    if [ -n "$EMBEDDINGS_GPU_SLOTS" ]; then
        if [ "${EMBEDDINGS_GPU_DEVICE_ID:-1}" = "0" ]; then
            echo "❌ EMBEDDINGS_GPU_DEVICE_ID=0 refused: GPU 0 runs unrelated work on this host"
            return 1
        fi
        if [ "$vram" -gt "$gpu_budget" ]; then
            echo "❌ embeddings GPU slots ($EMBEDDINGS_GPU_SLOTS) need ~${vram} MB VRAM, over EMBEDDINGS_GPU_BUDGET_MB=${gpu_budget}; serve them on CPU or use an idle card"
            return 1
        fi
    fi
}

# "VAR=default" entries of FRESH_EMBEDDINGS_PORT_VARS for the slots in EMBEDDINGS_SLOTS: the
# start-time port preflight must not refuse a run over a slot it does not start.
embeddings_enabled_port_entries() {
    local entry slot
    for entry in "${FRESH_EMBEDDINGS_PORT_VARS[@]}"; do
        slot="${entry:11:1}" # EMBEDDINGS_<S>_PORT
        case " ${EMBEDDINGS_SLOTS^^} " in *" ${slot} "*) echo "$entry" ;; esac
    done
}

# Exports what compose interpolates: the profile of each slot, the remote URL list (unless the
# operator set one), and each CPU container's memory limit derived from its own budget entry.
embeddings_export_env() {
    local slot urls="" profiles=""
    for slot in $EMBEDDINGS_SLOTS; do
        profiles="${profiles:+$profiles,}embeddings-$slot"
        urls="${urls:+$urls,}http://text-embeddings-$slot:8080"
        export "EMBEDDINGS_${slot^^}_MEM_LIMIT=$(($(_emb_var "$slot" RAM_MB "$EMBEDDINGS_DEFAULT_RAM_MB") + EMBEDDINGS_CONTAINER_OVERHEAD_MB))m"
    done
    export COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}$profiles"
    export SEARCH_EMBEDDING_REMOTE_URLS="${SEARCH_EMBEDDING_REMOTE_URLS:-$urls}"
}

# Validates, budget-checks and wires every slot, then appends the GPU overlay of each GPU slot.
# Refuses (rather than silently running on CPU) when a GPU slot has no nvidia runtime.
embeddings_configure() {
    [ -n "${WITH_EMBEDDINGS_FLAG:-}" ] || return 0
    embeddings_validate_slots || exit 2
    embeddings_budget_check || exit 2
    embeddings_export_env
    [ -n "$EMBEDDINGS_GPU_SLOTS" ] || return 0
    if [ -z "${DRY_RUN_FLAG:-}" ] && ! docker_runtime_has_nvidia; then
        echo "❌ --with-embeddings=<slot>:gpu needs the NVIDIA container runtime; use CPU slots instead"
        exit 2
    fi
    local slot file
    for slot in $EMBEDDINGS_GPU_SLOTS; do
        file="deploy/compose/services/docker-compose.embeddings-gpu-$slot.yml"
        if [ ! -f "$file" ]; then
            echo "⚠️  slot $slot is on gpu but $file not found"
            continue
        fi
        COMPOSE_FILES="$COMPOSE_FILES -f $file"
    done
}

embeddings_banner() {
    local slot
    echo "🔎 Adding text-embeddings-inference servers (deploy/compose/services/docker-compose.embeddings.yml), slots: $EMBEDDINGS_SLOTS"
    for slot in $EMBEDDINGS_SLOTS; do
        case " $EMBEDDINGS_GPU_SLOTS " in
            *" $slot "*) echo "   slot $slot: CUDA on GPU ${EMBEDDINGS_GPU_DEVICE_ID:-1}  http://text-embeddings-$slot:8080" ;;
            *) echo "   slot $slot: CPU  http://text-embeddings-$slot:8080" ;;
        esac
    done
    echo "   From host: http://localhost:<EMBEDDINGS_<SLOT>_PORT> (a=5191, b=5192, c=5193)"
    echo "   Sets SEARCH_EMBEDDING_PROVIDER=remote for backend and indexing workers"
}

embeddings_usage() {
    echo "  --with-embeddings[=<slots>] - Start one text-embeddings-inference (TEI) container per model"
    echo "                         slot (a|b|c; =a,b:gpu puts b on the CUDA image; =gpu is a:gpu) and set"
    echo "                         SEARCH_EMBEDDING_PROVIDER=remote. CPU by default; a RAM/VRAM budget check"
    echo "                         (EMBEDDINGS_RAM_BUDGET_MB, EMBEDDINGS_GPU_BUDGET_MB) refuses overcommit."
    echo "                         GPU: EMBEDDINGS_GPU_DEVICE_ID (default 1, never 0; not moved by --gpu-device)."
}
