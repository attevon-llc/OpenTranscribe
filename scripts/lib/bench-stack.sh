#!/bin/bash
# The compose file set and device env of `opentr.sh bench` (the otbench stack).
# Sourced by opentr.sh; `bench_stack_env` is called at the top of the bench arm and sets
# BENCH_COMPOSE. scripts/run_benchmark.py keeps the same lists in Python (BASE_FILES etc.).
#
# ot-engine is a service of docker-compose.yml, so every bench stack runs the Rust engine; the
# only engine overlay is its GPU reservation (docker-compose.engine-gpu.yml), on the bench
# worker's card. run_benchmark.py asserts the provider of every file is the engine's.

bench_stack_env() {
  # NOTE: docker-compose.override.yml is intentionally excluded -- it mounts ./backend:/app
  # which makes the running code track the current git branch instead of the built image.
  # docker-compose.bench.yml provides its own build/image definitions without source mounts.
  # shellcheck disable=SC2034  # read by the bench arm of opentr.sh, which sources this file
  BENCH_COMPOSE="-f docker-compose.yml -f docker-compose.gpu.yml -f docker-compose.bench.yml -f docker-compose.engine-gpu.yml"
  resolve_diar_native_models_dir
  export GPU_DEVICE_ID="${GPU_DEVICE_ID:-1}"
  export ENGINE_GPU_DEVICE_ID="${ENGINE_GPU_DEVICE_ID:-$GPU_DEVICE_ID}"
  engine_check_gpu "$ENGINE_GPU_DEVICE_ID"
  export OT_ENGINE_SECRET_FILE="${OT_ENGINE_SECRET_FILE:-$ENGINE_DEFAULT_SECRET}"
  engine_ensure_secret "$OT_ENGINE_SECRET_FILE"
}
