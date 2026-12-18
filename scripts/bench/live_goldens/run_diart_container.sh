#!/usr/bin/env bash
# Regenerates the golden fixtures whose generators need torch (diart, Silero) in a throwaway
# container and checks they are byte-equal to the committed ones, which proves they do not depend
# on the shared backend venv. Two steps, both on the same digest-pinned image:
#
#   1. install the hash-locked environment (requirements-goldens.txt) into a scratch directory,
#      with network;
#   2. generate with `--network none`, one thread, from the fetched references.
#
# Needs docker, network for step 1, and the references fetched (fetch_refs.py). Change the image
# digest or the lock only together with a regeneration.
#
#   scripts/bench/live_goldens/run_diart_container.sh
set -euo pipefail

# python:3.12-slim, multi-arch index digest read from the registry on 2026-12-06.
image='python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016'

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
refs_dir=${LIVE_REFS_DIR:-$repo/.claude/tmp/live-refs}
scratch=$repo/.claude/tmp/live-goldens-container
out_dir=$scratch/out

if [[ ! -d $refs_dir/diart || ! -d $refs_dir/silero_vad ]]; then
    echo "fetch the references first: python scripts/bench/live_goldens/fetch_refs.py" >&2
    exit 2
fi
mkdir -p "$scratch/venv" "$out_dir"

run=(docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1)

"${run[@]}" -v "$scratch/venv:/venv" \
    -v "$repo/scripts/bench/live_goldens:/work/scripts/bench/live_goldens:ro" "$image" bash -euo pipefail -c '
        python -m venv /venv
        /venv/bin/pip install --quiet --no-cache-dir --require-hashes --no-deps \
            --extra-index-url https://download.pytorch.org/whl/cpu \
            -r /work/scripts/bench/live_goldens/requirements-goldens.txt
    '

"${run[@]}" --network none -e CUDA_VISIBLE_DEVICES= -e PYTHONHASHSEED=0 \
    -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e MKL_NUM_THREADS=1 \
    -v "$scratch/venv:/venv:ro" \
    -v "$repo/scripts/bench/live_goldens:/work/scripts/bench/live_goldens:ro" \
    -v "$refs_dir:/refs:ro" -v "$out_dir:/out" "$image" bash -euo pipefail -c '
        for gen in vad_iter diart diart_many; do
            /venv/bin/python /work/scripts/bench/live_goldens/gen_$gen.py --refs-dir /refs --out /out/$gen
        done
    '

diff -u "$repo/engine/crates/ot-engine-vad/tests/fixtures/live/vad_iter.json" "$out_dir/vad_iter/vad_iter.json"
diff -u "$repo/engine/crates/ot-engine-live/tests/fixtures/diart/clustering.json" "$out_dir/diart/clustering.json"
diff -u "$repo/engine/crates/ot-engine-live/tests/fixtures/diart/aggregation.json" "$out_dir/diart/aggregation.json"
diff -u "$repo/engine/crates/ot-engine-live/tests/fixtures/diart/clustering_many.json" "$out_dir/diart_many/clustering_many.json"
echo "torch goldens reproduced in a clean container"
