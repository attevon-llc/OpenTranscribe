#!/usr/bin/env bash
# Runtime proof for issue #1372: the dev frontend image drops root and starts Vite on a reused
# root-owned node_modules/.svelte-kit volume with no manual step, and on brand-new volumes too.
# The static half lives in backend/tests/unit/tooling/test_frontend_dev_dockerfile_non_root.py.
#
# Builds only frontend/Dockerfile.dev. Everything it creates (image, containers, volumes) carries
# the label below and is removed on exit by that label alone; nothing else is touched or pruned.
#
# Usage: scripts/test/test-frontend-dev-nonroot.sh
# Exit codes: 0 pass, 1 a check failed, 4 not measured (no docker daemon).
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
L=com.opentranscribe.proof=frontend-nonroot
IMG=ot-fn-proof-dev:local
SRC=$(mktemp -d "${TMPDIR:-/tmp}/ot-fn-proof.XXXXXX")

docker info >/dev/null 2>&1 || {
    echo "not measured: no docker daemon" >&2
    exit 4
}

cleanup() {
    docker ps -aq --filter "label=$L" | xargs -r docker rm -f >/dev/null
    docker volume ls -q --filter "label=$L" | xargs -r docker volume rm >/dev/null
    docker rmi "$IMG" >/dev/null 2>&1 || true
    rm -rf "$SRC"
}
trap cleanup EXIT

nice -n 19 docker build -q --label "$L" -f "$ROOT/frontend/Dockerfile.dev" -t "$IMG" "$ROOT/frontend" >/dev/null
for v in nm1 sk1 nm2 sk2; do docker volume create --label "$L" "ot-fn-$v" >/dev/null; done
# Copy the source as git sees it (tracked, plus untracked files not ignored), never generated
# output: another pipeline leg can be writing coverage/ or build/ in this checkout meanwhile,
# and tar fails with "file changed as we read it". A tracked file deleted in the work tree is
# skipped rather than handed to tar.
git -C "$ROOT/frontend" ls-files -z --cached --others --exclude-standard |
    while IFS= read -r -d '' f; do if [[ -e "$ROOT/frontend/$f" ]]; then printf '%s\0' "$f"; fi; done |
    tar -C "$ROOT/frontend" --null -T - -cf - | tar -C "$SRC" -xf -

# check NAME NODE_MODULES_VOLUME SVELTE_KIT_VOLUME: start the dev server, then report who runs it.
check() {
    local name=$1 nm=$2 sk=$3 port code=000 vite_pid vite_uid
    docker run -d --name "$name" --label "$L" -p 127.0.0.1:0:5173 \
        -v "$SRC:/app" -v "$nm:/app/node_modules" -v "$sk:/app/.svelte-kit" "$IMG" >/dev/null
    for _ in $(seq 60); do
        port=$(docker port "$name" 5173/tcp | head -1 | sed 's/.*://')
        code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/" || true)
        [ "$code" = 200 ] && break
        sleep 2
    done
    echo "[$name] vite HTTP $code"
    vite_pid=$(docker exec "$name" sh -c "ps -o pid,args | grep '[v]ite' | head -1 | awk '{print \$1}'")
    vite_uid=$(docker exec "$name" stat -c %u "/proc/$vite_pid")
    echo "[$name] numeric uid of the vite process: $vite_uid"
    echo "[$name] node_modules owner: $(docker exec "$name" stat -c %u /app/node_modules)"
    [ "$code" = 200 ] && [ "$vite_uid" != 0 ]
}

echo "== 1. EXISTING root-owned volumes =="
# Populate both volumes from the image, then hand them to root: the state an old root image left.
docker run --rm --label "$L" --entrypoint true -v ot-fn-nm1:/app/node_modules -v ot-fn-sk1:/app/.svelte-kit "$IMG"
docker run --rm --label "$L" --entrypoint chown -v ot-fn-nm1:/app/node_modules -v ot-fn-sk1:/app/.svelte-kit \
    "$IMG" -R 0:0 /app/node_modules /app/.svelte-kit
echo "seeded owner: $(docker run --rm --label "$L" --entrypoint stat -v ot-fn-nm1:/app/node_modules "$IMG" -c %u /app/node_modules)"
check ot-fn-existing ot-fn-nm1 ot-fn-sk1
echo "== 2. BRAND-NEW volumes =="
check ot-fn-fresh ot-fn-nm2 ot-fn-sk2
echo "PASS: the dev frontend runs non-root on reused and new volumes"
