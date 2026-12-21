# shellcheck shell=bash
# Phase 11c of test-upgrade.sh: the voiceprint upgrade, end to end on the upgraded stack.
#
# The first boot of a release that ships it moves the `speakers` alias to `speakers_v5` and starts the upgrade run
# (backend/app/services/voiceprint_upgrade/detect.py). This phase waits, bounded by `timeout`,
# for that run to reach `complete` on the rehearsal's short corpus, then asserts the outcome the
# owner ruled on (the v0.8.0 speaker-embedding cutover design notes item 5):
#   VU-1  the run completed (not paused, stopped or failed)
#   VU-2  every speaker kept its display name (the phase-05 fc_snapshot_speaker_names snapshot)
#   VU-3  speakers_v5 is the only speaker index left; no speakers_v3 / speakers_v4 / _v3_backup
#   VU-4  the `speakers` alias points at speakers_v5 and nothing else
#
# There is no rollback past this upgrade (owner ruling). vu_rollback_not_offered records that in
# the report, so the rollback tail is not read as having proved the voiceprint indices restore.
#
# Whether a hop has the upgrade is DERIVED from the two migration chains, never a version number
# (scripts/release/CLAUDE.md): the TO tree ships VU_MIGRATION and the FROM release does not. A
# version gate (`>= 0.8.0`) recorded N/A for the 0.7.0 release that actually ships it, so VU-1..VU-4
# were never asserted (D-050 F4).
#
# Needs from the caller: REPO_ROOT, TO_VERSION, FROM_VERSION, TEST_ROOT, ONLY_ROLLBACK, and the
# lib/{assertions,versions}.sh helpers (as_record, ver_alembic_has_revision) and fc_snapshot_speaker_names from
# lib/feature-checks.sh, which sources this file.

#: The migration that ships the voiceprint upgrade's tables (backend/alembic/versions/v479_*).
VU_MIGRATION="v479"
#: Upper bound on the wait for the run (the short corpus finishes in minutes at 100% throttle).
: "${VU_WAIT_S:=1800}"
: "${VU_POLL_S:=15}"
# The scenario's opensearch service by label (sc_container) unless VU_OPENSEARCH_CONTAINER names one.
vu_opensearch_container() { printf '%s' "${VU_OPENSEARCH_CONTAINER:-$(sc_container opensearch)}"; }

# vu_applies -- 0 when this hop runs the voiceprint upgrade: the tree under test has VU_MIGRATION and
#   the FROM release (its worktree, FC_FROM_BACKEND_DIR) does not. A chain that cannot be read counts
#   as "runs" on the FROM side, so the phase is judged rather than skipped.
vu_applies() {
    local from="${FC_FROM_BACKEND_DIR:-$TEST_ROOT/worktree-${FROM_VERSION}/backend}" rc=0
    ver_alembic_has_revision "$REPO_ROOT/backend" "$VU_MIGRATION" >/dev/null 2>&1 || rc=$?
    ((rc != 1)) || return 1
    rc=0
    ver_alembic_has_revision "$from" "$VU_MIGRATION" >/dev/null 2>&1 || rc=$?
    ((rc != 0))
}

# vu_os PATH -- GET an OpenSearch path from inside its container (the port is not published).
vu_os() { docker exec "$(vu_opensearch_container)" curl -s --max-time 20 "http://localhost:9200/$1" 2>/dev/null || true; }

# vu_wait_complete -- 0 once the newest run is `complete`; non-zero on a terminal or paused
# state, or when `timeout` ends the wait. The final state is echoed.
vu_wait_complete() {
    local pg
    pg="$(fc_pg_container)"
    local sql="SELECT state || coalesce(':' || pause_reason, '') FROM voiceprint_upgrade_run ORDER BY id DESC LIMIT 1"
    timeout "$VU_WAIT_S" bash -c '
        while :; do
            s="$(docker exec "$1" psql -U postgres -d opentranscribe -tA -c "$3" 2>/dev/null | tr -d "[:space:]")" || s=""
            case "$s" in
                complete) echo "$s"; exit 0 ;;
                paused*|stopped|failed) echo "$s"; exit 3 ;;
            esac
            sleep "$2"
        done' _ "$pg" "$VU_POLL_S" "$sql"
}

phase_11c_voiceprint_upgrade() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    if ! vu_applies; then
        as_record NA "voiceprint upgrade (phase 11c)" "this hop does not run it: ${VU_MIGRATION} is not new between ${FROM_VERSION} and ${TO_VERSION}"
        return 0
    fi
    if ((ONLY_ROLLBACK == 1)); then
        as_record SKIP "voiceprint upgrade (phase 11c)" "--only-rollback resumes after the forward path"
        return 0
    fi
    local state rc=0
    state="$(vu_wait_complete)" || rc=$?
    if ((rc == 124)); then
        as_record FAIL "VU-1: voiceprint upgrade run completed" "still ${state:-running} after ${VU_WAIT_S}s"
    elif ((rc != 0)); then
        as_record FAIL "VU-1: voiceprint upgrade run completed" "run ended ${state:-with no run row}"
    else
        as_record PASS "VU-1: voiceprint upgrade run completed"
    fi

    # Speakers created after the snapshot (phase 11's upload) are new, not renamed: only every
    # BEFORE line must still be there.
    local before="$TEST_ROOT/snapshots/before/speaker_display_names.txt"
    local after="$TEST_ROOT/snapshots/after/speaker_display_names.vpu.txt" missing
    fc_snapshot_speaker_names "$after"
    missing="$(grep -Fvxf "$after" "$before" 2>/dev/null || true)"
    if [[ -s "$before" && -z "$missing" ]]; then
        as_record PASS "VU-2: every speaker kept its display name through the voiceprint upgrade"
    else
        as_record FAIL "VU-2: every speaker kept its display name through the voiceprint upgrade" \
            "lost or renamed: $(printf '%s' "$missing" | tr '\n' ' ')"
    fi

    local indices
    indices="$(vu_os '_cat/indices/speakers*?h=index' | tr -s '[:space:]' ' ')"
    if [[ " $indices " == *" speakers_v5 "* && " $indices " != *"speakers_v3"* && " $indices " != *"speakers_v4"* ]]; then
        as_record PASS "VU-3: speakers_v5 is the only speaker index"
    else
        as_record FAIL "VU-3: speakers_v5 is the only speaker index" "found: ${indices:-none}"
    fi

    local bound
    bound="$(vu_os '_cat/aliases/speakers?h=index' | tr -s '[:space:]' ' ')"
    if [[ "${bound// /}" == "speakers_v5" ]]; then
        as_record PASS "VU-4: the speakers alias points at speakers_v5 only"
    else
        as_record FAIL "VU-4: the speakers alias points at speakers_v5 only" "bound to: ${bound:-nothing}"
    fi
}

# vu_rollback_not_offered -- recorded once before the rollback tail of a hop that runs the upgrade.
vu_rollback_not_offered() {
    vu_applies || return 0
    as_record NA "rollback tail: speaker-index restore" \
        "not_offered: the ${TO_VERSION} voiceprint upgrade deletes the legacy speaker indices and offers no rollback (owner ruling); the tail's database assertions still run"
}
