#!/bin/bash
#
# Smoke check for the Rust engine (`ot-engine`) of an already-running stack
# (full-test-matrix.md, Stage 2, Cycle 2C). Starts nothing.
#
# WHAT THIS CHECKS
# -----------------
# The engine is a service of every stack and serves diarization, embeddings and redaction, so
# "the stack is up" says nothing about it. Five independent claims, each able to fail alone:
#   1. the container runs and has never restarted (a restart loop is the fault latch firing);
#   2. `ot-engine healthcheck --ready` exits 0 (/readyz 200: models verified and loaded);
#   3. every set `ot-engine models list` names reports `verified` from `models status --set`;
#   4. on a GPU profile, the engine's process holds non-zero device memory (nvidia-smi compute
#      apps matched to the container's host pids). The cpu profile is not asked for residency;
#   5. every served ROLE answers a real call (seen 2026-12: /readyz was 200 while /v1/embeddings
#      returned 503 to every call and the toxicity models were not served). The stack's backend
#      container runs `python -m app.scripts.engine_role_probe --strict`, which calls
#      embeddings, rerank, toxicity, PII (+ span model) and a 3 s transcribe+diarize job through
#      the app's own client code, and names each broken role with the engine's own error text.
#      A role the engine does not advertise fails; a probe that reports no role ok fails.
#
# Usage:
#   scripts/engine/engine-smoke.sh [--json] [--fresh NAME | --project P | --stock]
# The target is resolved through compose labels (scripts/lib/stack_target.py), like lite-smoke.sh.
#
# Exit codes: 0 pass · 1 check failed · 4 NOT MEASURED (no stack, no engine or backend container,
# or a GPU profile with no nvidia-smi to prove residency).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/stack-target.sh
source "$SCRIPT_DIR/../lib/stack-target.sh"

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

BACKEND="$(st_container backend)" || BACKEND=""
[[ -n "$BACKEND" ]] ||
    verdict not_measured "no running backend container in project $ST_PROJECT — the role probe runs inside it" 4

# The fixture is copied in (not read from a bind mount) so a production image, which ships no
# tests, is probed the same way. Bounded twice: the probe's own per-role budget and this timeout.
PROBE_AUDIO_IN_CONTAINER=/tmp/engine-role-probe.wav
docker cp "$SCRIPT_DIR/../../backend/tests/fixtures/media/fox_speech.wav" "$BACKEND:$PROBE_AUDIO_IN_CONTAINER" >/dev/null 2>&1 ||
    verdict fail "could not copy the probe audio into $BACKEND"
probe_err="$(mktemp)"
trap 'rm -f "$probe_err"' EXIT
probe_rc=0
# One line per role: `<status> <role> <code> <latency>  <detail or the engine's error text>`.
probe_out="$(timeout "${ENGINE_ROLE_PROBE_TIMEOUT_S:-150}" docker exec "$BACKEND" \
    python -m app.scripts.engine_role_probe --strict --audio "$PROBE_AUDIO_IN_CONTAINER" 2>"$probe_err")" || probe_rc=$?
if [[ $probe_rc -ne 0 ]]; then
    report="$(grep -v '^ok ' <<<"$probe_out" | tr '\n' ';' || true)"
    [[ -n "$report" ]] || report="no role report (probe exit $probe_rc): $(tail -n 5 "$probe_err" | tr '\n' ' ')"
    verdict fail "engine role probe failed in $ST_PROJECT — $report"
fi
roles_ok="$(grep -c '^ok ' <<<"$probe_out" || true)"
[[ "$roles_ok" -gt 0 ]] || verdict fail "engine role probe exited 0 but reported no role ok — it called nothing"

verdict pass "ot-engine ready in $ST_PROJECT: no restarts, every model set verified, $roles_ok roles answered a real call (profile: $profile)" 0
