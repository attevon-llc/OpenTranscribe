#!/usr/bin/env bash
# Fetches the pinned references, then writes (or with --check, verifies) every live golden with
# the shared backend venv, one thread, CPU only, and then the manifest. The torch goldens are also
# reproduced in a locked, networkless container: run_diart_container.sh.
#
#   scripts/bench/live_goldens/regen_all.sh [--check]
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
py=${LIVE_GOLDENS_PYTHON:-$repo/backend/venv/bin/python}
here=$repo/scripts/bench/live_goldens

export CUDA_VISIBLE_DEVICES='' PYTHONHASHSEED=0 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1

"$py" "$here/../bench/live_goldens/fetch_refs.py"
for gen in vad_iter endpoint_rules la2 diart diart_many voiceprint archive_keys; do
    "$py" "$here/gen_$gen.py" "$@"
done
if [[ ${1:-} == --check ]]; then
    "$py" "$here/../bench/live_goldens/manifest.py" --check
else
    "$py" "$here/../bench/live_goldens/manifest.py" --write
fi
