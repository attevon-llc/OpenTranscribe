#!/bin/bash
#
# Smoke check for the Rust engine (`ot-engine`) of an already-running stack
# (full-test-matrix.md, Stage 2, Cycle 2C). Starts nothing.
#
# WHAT THIS CHECKS
# -----------------
# The engine is a service of every stack and serves diarization, embeddings and redaction, so
# "the stack is up" says nothing about it. Four independent claims, each able to fail alone:
#   1. the container runs and has never restarted (a restart loop is the fault latch firing);
#   2. `ot-engine healthcheck --ready` exits 0 (/readyz 200: models verified and loaded);
#   3. every set `ot-engine models list` names reports `verified` from `models status --set`;
#   4. on a GPU profile, the engine's process holds non-zero device memory (nvidia-smi compute
#      apps matched to the container's host pids). The cpu profile is not asked for residency.
#
# Usage:
#   scripts/engine-smoke.sh [--json] [--fresh NAME | --project P | --stock]
# The target is resolved through compose labels (scripts/lib/stack_target.py), like lite-smoke.sh.
#
# Exit codes: 0 pass · 1 check failed · 4 NOT MEASURED (no stack, no engine container, or a GPU
# profile with no nvidia-smi to prove residency).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/stack-target.sh
source "$SCRIPT_DIR/lib/stack-target.sh"

JSON=0
TARGET_ARGS=()
while (($# > 0)); do
    case "$1" in
        --json) JSON=1 ;;
        --fresh | --project)
            TARGET_ARGS=("$1" "${2:?$1 needs a value}"); shift
            ;;
        --stock) TARGET_ARGS=(--stock) ;;
        -h | --help)
            sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; exit 0
            ;;
        *)
            echo "unknown option: $1" >&2; exit 2
            ;;
    esac
    shift
done

verdict() { # status reason [exit]
    if [[ $JSON -eq 1 ]]; then
        printf '{"status":"%s","reason":%s}\n' "$1" \
            "$(printf '%s' "$2" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')"
    elif [[ "$1" == pass ]]; then
        echo "✅ $2"
    else
        echo "⊘/❌ $2" >&2
    fi
    exit "${3:-1}"
}

st_target --no-banner ${TARGET_ARGS[@]+"${TARGET_ARGS[@]}"} ||
    verdict not_measured "cannot resolve the stack to check (see the stack-target line above)" 4
ENGINE="$(st_container ot-engine)" || ENGINE=""
[[ -n "$ENGINE" ]] || verdict not_measured "no running ot-engine container in project $ST_PROJECT — start the stack first" 4

restarts="$(docker inspect --format '{{.RestartCount}}' "$ENGINE" 2>/dev/null || echo unreadable)"
[[ "$restarts" == 0 ]] || verdict fail "$ENGINE restart count is '$restarts' — the engine is restarting (fault latch or crash)"

docker exec "$ENGINE" ot-engine healthcheck --ready >/dev/null 2>&1 ||
    verdict fail "$ENGINE is not ready (ot-engine healthcheck --ready failed): models not verified or not loaded"

sets="$(docker exec "$ENGINE" ot-engine models list 2>/dev/null || true)"
[[ -n "$sets" ]] || verdict fail "$ENGINE lists no model sets — nothing is provisioned"
unverified=""
for set_name in $sets; do
    [[ "$(docker exec "$ENGINE" ot-engine models status --set "$set_name" 2>/dev/null)" == *verified* ]] ||
        unverified="$unverified $set_name"
done
[[ -z "$unverified" ]] || verdict fail "$ENGINE model sets not verified:$unverified"

profile="$(docker exec "$ENGINE" printenv OT_ENGINE__GPU__PROFILE 2>/dev/null || echo unreadable)"
if [[ "$profile" != cpu ]]; then
    command -v nvidia-smi >/dev/null 2>&1 ||
        verdict not_measured "GPU profile '$profile' but nvidia-smi is unavailable — cannot prove device residency" 4
    engine_pids="$(docker top "$ENGINE" -eo pid 2>/dev/null | tail -n +2 | tr -d ' ')"
    resident=0
    while IFS=, read -r pid used; do
        pid="${pid// /}"
        used="${used//[^0-9]/}"
        [[ -n "$pid" && -n "$used" ]] || continue
        grep -qx "$pid" <<<"$engine_pids" && ((used > 0)) && resident=1
    done < <(nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits 2>/dev/null || true)
    ((resident == 1)) || verdict fail "GPU profile '$profile' but no ot-engine process holds device memory"
fi

verdict pass "ot-engine ready in $ST_PROJECT: no restarts, every model set verified (profile: $profile)" 0
