#!/bin/bash
# The compose file set and device env of `opentr.sh bench` (the otbench stack).
# Sourced by opentr.sh; `bench_stack_env` is called at the top of the bench arm and sets
# BENCH_COMPOSE. scripts/run_benchmark.py keeps the same lists in Python (BASE_FILES etc.).
#
# BENCH_DIAR_ENGINE=sidecar|engine (default sidecar) picks the diarization engine of the stack:
# the diar-native sidecar, or the v0.8.0 Rust engine (docker-compose.engine.yml and its GPU file,
# on the bench worker's card). run_benchmark.py reads the same variable and asserts the provider
# of every file against the selection.

bench_stack_env() {
  # NOTE: docker-compose.override.yml is intentionally excluded -- it mounts ./backend:/app
  # which makes the running code track the current git branch instead of the built image.
  # docker-compose.bench.yml provides its own build/image definitions without source mounts.
  #
  # The diarization overlays go LAST, the order every other stack uses (see add_gpu_overlay in
  # opentr.sh). Without them celery-worker has no DIAR_NATIVE_URL and every bench row measures
  # the PyAnnote fallback instead of the selected engine.
  local engine="${BENCH_DIAR_ENGINE:-sidecar}"
  # shellcheck disable=SC2034  # read by the bench arm of opentr.sh, which sources this file
  BENCH_COMPOSE="-f docker-compose.yml -f docker-compose.gpu.yml -f docker-compose.bench.yml -f docker-compose.diar-native.yml -f docker-compose.diar-native-gpu.yml"
  case "$engine" in
    sidecar) ;;
    # The engine replaces the sidecar overlays in place: both set DIAR_NATIVE_URL.
    engine) BENCH_COMPOSE="${BENCH_COMPOSE%% -f docker-compose.diar-native.yml*} -f docker-compose.engine.yml -f docker-compose.engine-gpu.yml" ;;
    *) echo "❌ BENCH_DIAR_ENGINE must be engine or sidecar (got '$engine')"; exit 2 ;;
  esac
  # The sidecar runs the image this bench builds, on the bench worker's card; so does the
  # redaction worker. Unset, both fall back to their compose default card.
  export DIAR_NATIVE_IMAGE="${DIAR_NATIVE_IMAGE:-opentranscribe-backend:bench}"
  resolve_diar_native_models_dir
  export GPU_DEVICE_ID="${GPU_DEVICE_ID:-1}"
  export DIAR_NATIVE_GPU="${DIAR_NATIVE_GPU:-$GPU_DEVICE_ID}"
  export REDACTION_GPU_DEVICE_ID="${REDACTION_GPU_DEVICE_ID:-$GPU_DEVICE_ID}"
  if [ "$engine" = "engine" ]; then
    export ENGINE_GPU_DEVICE_ID="${ENGINE_GPU_DEVICE_ID:-$GPU_DEVICE_ID}"
    engine_check_gpu "$ENGINE_GPU_DEVICE_ID"
    export OT_ENGINE_SECRET_FILE="${OT_ENGINE_SECRET_FILE:-$ENGINE_DEFAULT_SECRET}"
    engine_ensure_secret "$OT_ENGINE_SECRET_FILE"
  fi
}
