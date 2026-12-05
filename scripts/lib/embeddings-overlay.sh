#!/bin/bash
# `./opentr.sh start dev --with-embeddings[=gpu]`: the optional TEI embedding sidecar
# (docker-compose.embeddings.yml; docs-site/docs/operations/embeddings-server.md).
# Sourced by opentr.sh, never run on its own. opentr.sh keeps the dispatch the isolation test
# scans (the flag->file table row, the --fresh aux block, the ports preflight); everything else
# about this overlay lives here so opentr.sh does not grow.

# Services the overlay defines; re-pinned into the fresh project like diar-native. The host ports
# take the --fresh offset. EMBEDDINGS_GPU_DEVICE_ID is deliberately NOT offset: a port offset
# must never renumber a GPU.
# shellcheck disable=SC2034  # both arrays are read by opentr.sh's --fresh dispatch, which sources this file
FRESH_EMBEDDINGS_SERVICES=(text-embeddings text-embeddings-next)
# shellcheck disable=SC2034  # see above
FRESH_EMBEDDINGS_PORT_VARS=(
  "EMBEDDINGS_PORT=5191"        # TEI, current model   → :8080
  "EMBEDDINGS_NEXT_PORT=5192"   # TEI, switch profile  → :8080
)

EMBEDDINGS_GPU_OVERLAY="docker-compose.embeddings-gpu.yml"

# Usage: embeddings_parse_flag <--with-embeddings|--with-embeddings=gpu>; non-zero on a bad value.
embeddings_parse_flag() {
  case "$1" in
    --with-embeddings)     WITH_EMBEDDINGS_FLAG="--with-embeddings" ;;
    --with-embeddings=gpu) WITH_EMBEDDINGS_FLAG="--with-embeddings"; EMBEDDINGS_GPU_FLAG="gpu" ;;
    *) echo "❌ --with-embeddings takes no value or =gpu (got '$1')"; return 1 ;;
  esac
}

# --with-embeddings=gpu: the CUDA image and device reservation, additive to the CPU overlay.
# Refuses (rather than silently running on CPU) when no nvidia runtime is present.
add_embeddings_gpu_overlay() {
  [ -n "${WITH_EMBEDDINGS_FLAG:-}" ] && [ -n "${EMBEDDINGS_GPU_FLAG:-}" ] || return 0
  if [ ! -f "$EMBEDDINGS_GPU_OVERLAY" ]; then
    echo "⚠️  --with-embeddings=gpu specified but $EMBEDDINGS_GPU_OVERLAY not found"
    return 0
  fi
  if [ -z "${DRY_RUN_FLAG:-}" ] && ! docker_runtime_has_nvidia; then
    echo "❌ --with-embeddings=gpu needs the NVIDIA container runtime; use --with-embeddings for the CPU image"
    exit 2
  fi
  COMPOSE_FILES="$COMPOSE_FILES -f $EMBEDDINGS_GPU_OVERLAY"
}

embeddings_banner() {
  echo "🔎 Adding text-embeddings-inference sidecar (docker-compose.embeddings.yml)"
  echo "   From containers: http://text-embeddings:8080   From host: http://localhost:${EMBEDDINGS_PORT:-5191}"
  echo "   Sets SEARCH_EMBEDDING_PROVIDER=remote for backend and indexing workers"
  if [ -n "${EMBEDDINGS_GPU_FLAG:-}" ]; then
    echo "   CUDA image on GPU ${EMBEDDINGS_GPU_DEVICE_ID:-1} (docker-compose.embeddings-gpu.yml)"
  else
    echo "   CPU image (add =gpu for the CUDA image)"
  fi
}

embeddings_usage() {
  echo "  --with-embeddings[=gpu] - Start a text-embeddings-inference (TEI) sidecar (localhost:5191)"
  echo "                         and set SEARCH_EMBEDDING_PROVIDER=remote for search indexing."
  echo "                         CPU image by default; =gpu uses the CUDA image on"
  echo "                         EMBEDDINGS_GPU_DEVICE_ID (default 1, never 0; not moved by"
  echo "                         --gpu-device). Model/revision: SEARCH_EMBEDDING_MODEL_ID/_REVISION."
}
