#!/bin/bash
# Build, check and reset the multi-user scale dataset on an ISOLATED --fresh stack.
#
#   ./opentr.sh scale-data plan --dataset t1 --tier T1             # exact row counts, no stack needed
#   ./opentr.sh scale-data seed-synthetic --fresh seedstack --owner a@b.c --name synth --meetings 50
#   ./opentr.sh scale-data seed-export --from-stack --fresh seedstack --name private1
#   OTLOAD_BOT_PASSWORD=... ./opentr.sh scale-data build --fresh perf --dataset t1 --tier T1 --bundle synth
#   OTLOAD_BOT_PASSWORD=... ./opentr.sh scale-data verify --fresh perf --dataset t1
#   ./opentr.sh scale-data snapshot|restore|reset-run|clean --fresh perf ...
#   ./opentr.sh scale-data seed-rows --fresh perf1337 --files 1000    # the #1337 query-review row seed
#
# Resolves the --fresh stack's OBSERVED ports (scripts/lib/stack-target.sh), then runs
# `python -m app.scripts.scale_dataset <subcommand>`, which refuses any target whose host and ports
# differ from the ones this script proved (OTLOAD_TARGET_*). Design: docs/design/multi-user-scale-test_plan.md 7.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
    sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
fi
SUB="$1"; shift

FRESH=""
HAS_API_URL=""
prev=""
for arg in "$@"; do
    [[ "$prev" == "--fresh" ]] && FRESH="$arg"
    [[ "$arg" == "--api-url" ]] && HAS_API_URL="yes"
    prev="$arg"
done

EXTRA=()
if [[ "$SUB" != "plan" ]]; then
    if [[ -z "$FRESH" ]]; then
        echo "--fresh NAME is required: this tool only writes to an isolated stack." >&2
        exit 2
    fi
    # shellcheck source=scripts/lib/stack-target.sh
    source "${REPO_ROOT}/scripts/lib/stack-target.sh"
    st_target --fresh "$FRESH" || exit $?
    export POSTGRES_HOST="${POSTGRES_HOST:-localhost}" OPENSEARCH_HOST="${OPENSEARCH_HOST:-localhost}"
    export MINIO_HOST="${MINIO_HOST:-localhost}"
    # The proof the Python guard checks (isolation.py): the resolver verified these ports belong to
    # ST_PROJECT, so the process may connect to exactly them and nowhere else.
    export OTLOAD_TARGET_FRESH="$ST_FRESH_NAME" OTLOAD_TARGET_PROJECT="$ST_PROJECT"
    export OTLOAD_TARGET_PG="${POSTGRES_HOST}:${POSTGRES_PORT:-}"
    export OTLOAD_TARGET_OS="${OPENSEARCH_HOST}:${OPENSEARCH_PORT:-}"
    export OTLOAD_TARGET_MINIO="${MINIO_HOST}:${MINIO_PORT:-}"
    if [[ "$SUB" == "verify" && -z "$HAS_API_URL" && -n "${BACKEND_PORT:-}" ]]; then
        EXTRA=(--api-url "http://localhost:${BACKEND_PORT}")
    fi
fi

VENV_PY="${OPENTRANSCRIBE_VENV_PYTHON:-}"
if [[ -z "$VENV_PY" ]]; then
    search="$REPO_ROOT"
    while [[ "$search" != "/" ]]; do
        if [[ -x "${search}/backend/venv/bin/python" ]]; then
            VENV_PY="${search}/backend/venv/bin/python"
            break
        fi
        search="$(dirname "$search")"
    done
fi
[[ -n "$VENV_PY" ]] || {
    echo "No backend venv found (backend/CLAUDE.md)." >&2; exit 2
}

cd "${REPO_ROOT}/backend"
PYTHONPATH="${REPO_ROOT}/backend" exec "$VENV_PY" -m app.scripts.scale_dataset \
    --results-dir "${LOADTEST_RESULTS_DIR:-${REPO_ROOT}/loadtest-results}" \
    "$SUB" "$@" ${EXTRA[@]+"${EXTRA[@]}"}
