#!/bin/bash
# Sourced by scripts/test/run-dev-tests.sh: the engine role smoke as the dev gate's FIRST phase.
#
# scripts/engine/engine-smoke.sh checks readiness, residency and a real call to every served role
# (embeddings, rerank, toxicity, PII, transcribe+diarize). An engine that answers "ready" while
# one of them is broken used to be found by the integration phase, 900 s per test later. A
# failure here is found in about a minute, and the backend and e2e phases are not started
# (engine_smoke_phase returns non-zero and the caller skips them). run-integration-tests.sh would repeat the same smoke,
# so it is told it has been done (OT_ENGINE_SMOKE_AT_ENTRY, like OT_TEST_DATA_SWEEP_AT_ENTRY).
#
# A CALLER that already ran this smoke against the same stack says so the same way: with
# OT_ENGINE_SMOKE_AT_ENTRY=parent in the environment this run skips it (the release `test`
# stage calls run-dev-tests.sh twice on one stack and runs the smoke in the first call only).
#
# Needs from the caller: run_phase, PHASE_STATUS, REPO_ROOT, RUN_BACKEND, RUN_E2E.

engine_smoke_phase() {
    [[ "$RUN_BACKEND" == "true" || "$RUN_E2E" == "true" ]] || return 0
    if [[ "${OT_ENGINE_SMOKE_AT_ENTRY:-}" == "parent" ]]; then
        echo "==> engine smoke: already run against this stack by the caller (OT_ENGINE_SMOKE_AT_ENTRY=parent)" >&2
        return 0
    fi
    run_phase "engine readiness and role probe (engine-smoke.sh)" \
        "$REPO_ROOT/scripts/engine/engine-smoke.sh"
    export OT_ENGINE_SMOKE_AT_ENTRY=parent
    [[ "${PHASE_STATUS[-1]}" == "PASS" ]]
}
