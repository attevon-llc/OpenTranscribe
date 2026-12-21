#!/bin/bash
# Sourced by scripts/test/run-integration-tests.sh. A release `test` shard (scripts/release/60-test.sh
# with OT_TEST_SHARDS>1, each shard its own stack) takes its slice of the gate by environment, because
# run-dev-tests.sh calls the gate with fixed flags:
#   GATE_LIVE_SPLIT=<group>/<splits>  run only that pytest-split group of the LIVE integration lane, and
#                                     write its node ids and the unsplit lane's (integration.manifest,
#                                     integration.full.manifest) for scripts/guards/check_shard_coverage.py
#   GATE_DURATIONS_PATH=<json>        pytest-split durations (missing: an even split by test count). A relative
#                                     path is read from the repo root, as test-shards.sh names it, not from
#                                     backend/ where the lane's pytest runs. With OT_TEST_STORE_DURATIONS=1
#                                     its directory is created here: pytest-split opens the file for writing
#                                     at session finish and makes no directory, so a missing one failed the
#                                     phase after every test had passed (D-026). A run that does not store
#                                     only reads the file and creates nothing.
#   GATE_PHASES=live-integration      run only the sweep, the engine probe and the live lane; every other
#                                     phase (and the self-contained lane) runs on the shard with the
#                                     default GATE_PHASES=all
# Unset, the gate runs every phase unsplit, as before.

# gate_shard_live_only: prints true or false (GATE_PHASES). A malformed value returns 1 with the
# reason: a usage error, never an empty or a whole run.
gate_shard_live_only() {
    case "${GATE_PHASES:-all}" in
        all) echo false ;;
        live-integration)
            echo -e "${YELLOW}GATE_PHASES=live-integration: only the live integration lane runs here; every other phase runs on another shard${NC}" >&2
            echo true
            ;;
        *)
            echo -e "${RED}GATE_PHASES must be all or live-integration, got '${GATE_PHASES}'${NC}" >&2
            return 1
            ;;
    esac
}

# gate_shard_split: prints the live lane's pytest-split arguments, one per line (nothing when
# GATE_LIVE_SPLIT is unset). A malformed value returns 1 with the reason.
gate_shard_split() {
    [ -n "${GATE_LIVE_SPLIT:-}" ] || return 0
    if [[ ! "$GATE_LIVE_SPLIT" =~ ^([1-9][0-9]*)/([1-9][0-9]*)$ ]] || ((BASH_REMATCH[1] > BASH_REMATCH[2])); then
        echo -e "${RED}GATE_LIVE_SPLIT must be <group>/<splits>, got '${GATE_LIVE_SPLIT}'${NC}" >&2
        return 1
    fi
    # duration_based_chunks keeps the collection order in contiguous ranges, so a live module stays on
    # one shard except at a cut (its module-scoped state, e.g. the fusion index-counter check, with it).
    local splits="${BASH_REMATCH[2]}" group="${BASH_REMATCH[1]}" durations="${GATE_DURATIONS_PATH:-$GATE_ARTIFACT_DIR/no-durations.json}"
    if [[ "$durations" != /* ]]; then
        durations="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/$durations"
    fi
    if [[ "${OT_TEST_STORE_DURATIONS:-}" == 1 ]]; then
        # Same-path mount: the gate container (uid 1000, as the checkout's owner) writes it.
        mkdir -p -- "$(dirname -- "$durations")" || return 1
    fi
    # One token: pytest picks its rootdir before pytest-split registers --durations-path, so a
    # separate value that exists becomes a path argument and the repo root's pyproject.toml the
    # config (D-055, backend/tests/unit/tooling/test_shard_split_keeps_suite_config.py).
    printf '%s\n' -p tests.shard_manifest --splits "$splits" --group "$group" \
        --splitting-algorithm duration_based_chunks "--durations-path=$durations"
    [[ "${OT_TEST_STORE_DURATIONS:-}" != 1 ]] || printf '%s\n' --store-durations
}

# gate_shard_reference <live lane command without its split>: collect it unsplit into
# integration.full.manifest, the reference the shard manifests are checked against. Returns 1 when the
# collection fails (the caller exits 70: the harness, not the code).
gate_shard_reference() {
    if ! OT_SHARD_MANIFEST="$GATE_ARTIFACT_DIR/integration.full.manifest" \
        "$@" -p tests.shard_manifest --collect-only -q >/dev/null; then
        echo -e "${RED}HARNESS FAILED: could not collect the unsplit live lane for the shard manifest${NC}"
        return 1
    fi
}
