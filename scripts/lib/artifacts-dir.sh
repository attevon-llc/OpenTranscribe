#!/bin/bash
#
# scripts/lib/artifacts-dir.sh — one durable folder for a wave's test evidence.
#
# Sourced, not an entry point. The test runners kept their junit XML, coverage and logs under
# /tmp (run-integration-tests.sh: /tmp/ot-integration-gate; run-backend-tests.sh:
# /tmp/ot-backend-tests/<hash>/runs; run-e2e.sh: /tmp/ot-e2e-gate; run-dev-tests.sh: a fresh
# /tmp/ot-run-dev-tests.* dir). /tmp is cleaned mid-session, so a wave's evidence was gone before
# the next wave could compare test ids (KR-P002: w-pre/junit-backend/runs/ came back empty).
#
# `OT_ARTIFACTS_DIR=<dir>` (or `--artifacts <dir>` on run-dev-tests.sh, run-integration-tests.sh
# and run-e2e.sh) moves every runner's output under <dir>:
#
#   <dir>/report/        run-dev-tests.sh: phase logs, stack bring-up logs
#   <dir>/backend/       run-integration-tests.sh: unit.xml, integration.xml, ..., coverage.xml, run.log
#   <dir>/e2e/           run-e2e.sh: e2e-phase1.xml, e2e-chat.xml, e2e-visual.xml, playwright-*/, run.log
#   <dir>/pipeline-smoke/  the --with-pipeline-smoke e2e run
#   <dir>/backend-runs/  run-backend-tests.sh: <checkout hash>/{last.*, runs/}
#
# Use one directory per wave: a second run into the same directory overwrites files of the same
# name and appends to run.log. An explicit per-runner variable (GATE_ARTIFACT_DIR,
# E2E_ARTIFACT_DIR, OT_TEST_OUT_DIR) still wins over this one.

# artifacts_set_root DIR — absolute, created, exported as OT_ARTIFACTS_DIR for child runners.
artifacts_set_root() {
    OT_ARTIFACTS_DIR="$(realpath -m -- "$1")"
    mkdir -p -- "$OT_ARTIFACTS_DIR"
    export OT_ARTIFACTS_DIR
}

# artifacts_dir COMPONENT FALLBACK — the directory for one component: <root>/<component> when a
# root is set, else FALLBACK (the runner's legacy default, which may be empty).
artifacts_dir() {
    if [[ -n "${OT_ARTIFACTS_DIR:-}" ]]; then
        printf '%s/%s\n' "$OT_ARTIFACTS_DIR" "$1"
    else
        printf '%s\n' "${2:-}"
    fi
}

# artifacts_tee_log COMPONENT — keep this process's whole output in <root>/<component>/run.log as
# well as on the terminal. A no-op without a root, and when a parent runner already logs (it
# exports OT_ARTIFACTS_LOGGED), so one run never writes the same lines twice.
artifacts_tee_log() {
    [[ -n "${OT_ARTIFACTS_DIR:-}" && -z "${OT_ARTIFACTS_LOGGED:-}" ]] || return 0
    local dir
    dir="$(artifacts_dir "$1" "")"
    mkdir -p -- "$dir"
    export OT_ARTIFACTS_LOGGED=1
    # The terminal's own stdout/stderr, kept so artifacts_wait_tee can hand them back: tee only
    # sees EOF (and so only flushes its last lines) once nothing holds the pipe's write end.
    exec {_OT_TEE_FD1}>&1 {_OT_TEE_FD2}>&2
    exec > >(tee -a "$dir/run.log") 2>&1
    OT_ARTIFACTS_TEE_PID=$!
    # A script that arms its own EXIT trap later (test-data-sweep.sh's) replaces this one and
    # calls artifacts_wait_tee itself; two top-level EXIT traps would drop the sweep (scripts/CLAUDE.md).
    if [[ -z "$(trap -p EXIT)" ]]; then trap artifacts_wait_tee EXIT; fi
}

# artifacts_wait_tee — end the run's log tee and wait (bounded, 10 s) for it to write its last
# lines. Without it the process-substitution tee outlives the script and the tail of run.log can
# be lost. Idempotent; a no-op when artifacts_tee_log did not start a tee.
artifacts_wait_tee() {
    local pid="${OT_ARTIFACTS_TEE_PID:-}" i
    [[ -n "$pid" ]] || return 0
    OT_ARTIFACTS_TEE_PID=""
    exec 1>&"$_OT_TEE_FD1" 2>&"$_OT_TEE_FD2"
    exec {_OT_TEE_FD1}>&- {_OT_TEE_FD2}>&-
    for ((i = 0; i < 100; i++)); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
    done
    wait "$pid" 2>/dev/null || true
}
