#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: phases 10-12: the upgrade assertions and report, new data after upgrade, feature checks, the rollback precondition.
# Defines functions only (plus the shared state the phases read); needs the caller's variables and libs.

# The caller runs under these options; restating them lets shellcheck see that errexit is on here.
set -euo pipefail

phase_10_assert_and_report() {
    _init_report

    # ─── Snapshot diffs ─────────────────────────────────────────────────
    local pre="$TEST_ROOT/snapshots/before"
    local post="$TEST_ROOT/snapshots/after"

    # Compare media_file rows case-insensitively because v0.3.3 stores
    # filestatus as a native PG enum (uppercase: COMPLETED) and v0.4.0 stores
    # it as VARCHAR (lowercase: completed) after the v073 enum→varchar
    # migration. The IDs and filenames must match exactly; only the case of
    # the status string changes — that's the migration doing its job.
    if diff -q <(tr '[:upper:]' '[:lower:]' <"$pre/media_files.txt") <(tr '[:upper:]' '[:lower:]' <"$post/media_files.txt") >/dev/null 2>&1; then
        as_record PASS "media_file rows preserved (case-insensitive)"
    else
        as_record FAIL "media_file rows preserved (case-insensitive)" \
            "$(diff -u "$pre/media_files.txt" "$post/media_files.txt" | head -10 | tr '\n' ' ')"
    fi
    as_assert_diff_files "transcript_segment counts preserved" "$pre/segment_counts.txt" "$post/segment_counts.txt"
    as_assert_diff_files "MinIO ETag list unchanged" "$pre/minio_etags.json" "$post/minio_etags.json"

    # Alembic head should advance
    local pre_head post_head expected_head
    pre_head=$(<"$pre/alembic_head.txt")
    post_head=$(<"$post/alembic_head.txt")
    # Derived from the down_revision graph, not `grep | tail -1`. That old form
    # sorted by FILENAME and only worked by luck of 3-digit zero-padded ids; the
    # chain is already non-contiguous (v130->v071, v073->v140, two v270* files,
    # v375-v381 renumbered), and a 4-digit id or a second head would have made it
    # silently assert the wrong revision.
    expected_head=$(ver_alembic_head "$REPO_ROOT/backend")
    # Only a claim when the TO release's own migration chain actually differs from
    # the FROM release's (expected_head vs pre_head, both derived, never assumed) --
    # a patch/dependency-only release can legitimately ship zero new migrations (this
    # v0.5.0 -> v0.5.1 hop does), in which case the head correctly does NOT advance
    # and asserting otherwise would fail a healthy upgrade. "alembic head matches
    # current head" below is the assertion that holds unconditionally either way.
    if [[ "$expected_head" != "$pre_head" ]]; then
        as_assert_ne "alembic head advanced" "$pre_head" "$post_head"
    else
        as_record SKIP "alembic head advanced" \
            "${FROM_VERSION:-FROM} and the current checkout share the same derived head ($expected_head) -- this hop adds no migrations, so there is nothing to advance to"
    fi
    as_assert_eq "alembic head matches current head" "$expected_head" "$post_head"

    # The FROM release's head, MEASURED off the running stack vs DERIVED from
    # that release's own migration chain in the phase-03 worktree.
    #
    # This pair is what replaced expected-schemas.tsv. That file claimed to be
    # "the single source of truth for what head release X shipped with", was
    # hand-maintained, was read by no script, and never got its v0.4.1 row. Both
    # sides here are computed, so there is nothing to forget to update — and it
    # is a strictly stronger claim: the TSV only ever recorded what someone typed.
    local from_worktree="$TEST_ROOT/worktree-${FROM_VERSION}"
    if [[ -d "$from_worktree/backend/alembic/versions" ]]; then
        local derived_from_head
        if derived_from_head=$(ver_alembic_head "$from_worktree/backend" 2>/dev/null); then
            if [[ "$pre_head" == *"absent"* ]]; then
                # Pre-Alembic releases (v0.3.3 bootstrapped via init_db.sql) have
                # no alembic_version row to measure; the derivation still applies.
                as_record SKIP "$FROM_VERSION shipped head (measured vs derived)" \
                    "pre-Alembic schema: $derived_from_head derived, nothing recorded in the DB"
            else
                as_assert_eq "$FROM_VERSION shipped head (measured == derived)" \
                    "$derived_from_head" "$pre_head"
            fi
        else
            as_record SKIP "$FROM_VERSION shipped head" "chain in the worktree is not single-headed"
        fi
    else
        as_record SKIP "$FROM_VERSION shipped head" "worktree not present (resumed run?)"
    fi

    # Transcript prefix check (per file)
    if [[ -f "$TEST_ROOT/seeded-file-ids.txt" ]]; then
        while IFS= read -r fid; do
            local detail
            detail=""
            if detail="$(python3 "$LIB_DIR/transcript-compare.py" prefix "$pre/transcript-$fid.json" "$post/transcript-$fid.json")"; then
                as_record PASS "transcript prefix preserved for file $fid"
            else
                as_record FAIL "transcript prefix preserved for file $fid" "$detail"
            fi
        done <"$TEST_ROOT/seeded-file-ids.txt"
    fi

    # ─── New-feature liveness checks ────────────────────────────────────
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" || true
    local code

    # Docs are a security surface, not a liveness check: a hardened deployment
    # publishes none of /api/docs, /api/redoc, /api/openapi.json. 404 is the
    # CORRECT answer for a real install, so assert whichever the deployment is
    # configured for. Same correction as the fresh-install scenario.
    local docs_enabled
    # python-dotenv, not grep/cut (issue #590).
    docs_enabled=$(python3 "$SCRIPT_DIR/../lib/env_reader.py" \
        "$TEST_ROOT/after/.env" ENABLE_API_DOCS |
        tr '[:upper:]' '[:lower:]' || true)
    code=$(curl -o /dev/null -s -w '%{http_code}' "http://localhost:${TEST_BACKEND_PORT}/api/docs")
    if [[ "$docs_enabled" == "true" || "$docs_enabled" == "1" || "$docs_enabled" == "yes" ]]; then
        as_assert_http "API docs reachable post-upgrade (opted in)" 200 "$code"
    else
        as_assert_http "API docs NOT exposed post-upgrade (hardened)" 404 "$code"
    fi

    # Same class as B-8 below and #617/#618: guard the curl so a transient
    # failure here is recorded as a FAIL rather than crashing the whole
    # script under set -e and silently truncating every phase after it
    # (phases 11-18 never ran the first time this fired -- no assertion
    # summary, no .phase/10.done marker, just a bare "rehearse failed").
    local frontend_url="http://localhost:${TEST_FRONTEND_PORT}/"
    ac_wait_for_frontend "$frontend_url" 900 || true
    local code
    if code="$(curl -o /dev/null -s -w '%{http_code}' "$frontend_url")"; then
        as_assert_http "frontend reachable post-upgrade" 200 "$code"
    else
        as_record FAIL "frontend reachable post-upgrade" "curl failed to reach $frontend_url"
    fi

    # ── The upgrade is running the NEW code ────────────────────────────────
    #
    # Without this, everything above only proves "a stack came up after the
    # compose swap". With pull_policy:never plus local tag pinning, a silently
    # stale image is genuinely reachable, and every data assertion would still
    # pass against the OLD binary.
    local running_version
    running_version=$(curl -fsS --max-time 10 "$API_BASE/version" 2>/dev/null |
        grep -o '"version"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | cut -d'"' -f4 || echo "")
    # De-vacuum: "${running_version:-none}" defaults an EMPTY response to the
    # string "none", and "unknown" != "none" is trivially true — so a curl
    # failure or an unparseable body silently satisfied the build-arg-contract
    # check below without the endpoint ever having answered anything.
    as_assert "running version returned a version field" '[[ -n "$running_version" ]]'
    as_assert_eq "running version is the version under test" \
        "$TO_VERSION" "$(ver_normalize "${running_version:-none}" 2>/dev/null || echo "${running_version:-none}")"
    as_assert_ne "running version is not 'unknown' (build-arg contract)" "unknown" "${running_version:-none}"

    # ── API contract: no route silently disappeared ────────────────────────
    #
    # This replaced a hardcoded "the MFA endpoint was 404 in v0.3.3" probe, which
    # asserted one fact about one pair of releases and rotted the moment FROM
    # moved. Diffing the OpenAPI route sets needs no maintenance AND catches a
    # class the old probe could not: an endpoint REMOVED between releases, which
    # breaks every existing client.
    local before_routes="$TEST_ROOT/snapshots/before/routes.txt"
    local after_routes="$TEST_ROOT/snapshots/after/routes.txt"
    if [[ -s "$before_routes" && -s "$after_routes" ]]; then
        # Captured whole, then capped in-shell — NOT `comm ... | head -20`. Under
        # `set -euo pipefail` a release that removed more than 20 routes would make `head`
        # exit at line 20, `comm` take SIGPIPE (141), `pipefail` make 141 the pipeline's
        # status, and this ASSIGNMENT abort the script — truncating every phase after it
        # exactly as #617 did, and doing so precisely when the finding is most severe.
        # The capture is deliberately NOT `|| true`-guarded: a genuine `comm` failure must
        # still abort rather than yield an empty `removed`, which would pass the assertion
        # below vacuously. `mapfile` reads a here-string (temp-file backed, measured safe at
        # 3 MB), so the cap itself introduces no new pipeline.
        local removed added all_removed
        local -a removed_lines=()
        all_removed="$(comm -23 "$before_routes" "$after_routes")"
        removed=""
        if [[ -n "$all_removed" ]]; then
            mapfile -t -n 20 removed_lines <<<"$all_removed"
            removed="$(printf '%s\n' "${removed_lines[@]}")"
        fi
        added=$(comm -13 "$before_routes" "$after_routes" | wc -l)

        as_assert "no API route removed by the upgrade" '[[ -z "$removed" ]]'
        [[ -n "$removed" ]] && gr_warn "routes gone after upgrade:"$'\n'"$removed"

        # A release that adds nothing to the API is not necessarily wrong, so
        # this is informational — it is the cheap sanity check that the new
        # image really is different from the old one.
        gr_log "API routes added by this upgrade: $added"
    else
        as_record SKIP "API route diff" "openapi.json not served (hardened: ENABLE_API_DOCS unset) — set it to exercise the route diff"
    fi

    # Neural search readiness: the same strict assertion Scenario A uses. It confirms the engine
    # that produces the search embeddings is ready post-upgrade, not that hybrid search silently
    # fell back to BM25.
    #
    # The engine loads its models after the process serves, so this polls. The budget
    # (ENGINE_READY_TIMEOUT_S, lib/api-client.sh) is one number for all three scenarios.
    local engine_sets_verified=0
    engine_sets_verified=$(ac_wait_for_engine_ready) || true
    as_assert_ge "ot-engine ready post-upgrade, model sets verified (neural search active)" "$engine_sets_verified" 1

    # Hybrid search smoke — confirm the seeded transcript is still queryable
    # via the semantic path after the migration + reindex. After a v0.3.x →
    # 0.4.x upgrade, the existing transcripts need to be re-indexed with
    # neural embeddings (background task that runs after the ML model
    # deploys). This can take several minutes for the embedding task to pick
    # up pre-existing segments and compute vectors for them — poll up to 10
    # minutes.
    local hits=0
    local hit_wait=0
    while [ "$hit_wait" -lt 600 ]; do
        hits=$(ac_search "the" 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(d.get("total_results") or len(d.get("results") or d.get("hits") or []))
' 2>/dev/null || echo 0)
        [ "$hits" -ge 1 ] && break
        sleep 10
        hit_wait=$((hit_wait + 10))
    done
    as_assert_ge "hybrid search returns hits post-upgrade" "$hits" 1
}

# ─── Phase 11: does the upgraded stack still do its JOB? ────────────────────
#
# Everything up to here proves the OLD data survived and the new code answers
# HTTP. Neither proves the upgraded deployment can still process NEW work —
# and that is the failure a user actually notices. The paths this exercises are
# the ones an upgrade is most likely to break and the assertions above cannot
# see: Celery workers picking up a task under the new image, the ASR model
# loading against a possibly-changed cache layout, the OpenSearch index
# accepting writes under the new mapping, and the new row satisfying the
# migrated schema's constraints rather than merely the old rows doing so.
#
# A migration that leaves existing rows intact but makes every INSERT fail is
# a complete upgrade failure that phases 06-10 would report as a clean pass.
phase_11_new_data_post_upgrade() {
    API_BASE="${API_BASE:-http://localhost:${TEST_BACKEND_PORT}/api}"
    export API_BASE
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE

    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" || {
        as_record FAIL "login to upgraded stack for new-data test"
        return 0
    }

    # Deliberately a DIFFERENT file from the ones phase 05 seeded, so a pass
    # cannot come from re-reading pre-upgrade state.
    local seeded="$TEST_ROOT/seeded-media-names.txt"
    local new_media=""
    while IFS= read -r f; do
        if [[ -f "$seeded" ]] && grep -Fxq "${f##*/}" "$seeded"; then
            continue
        fi
        new_media="$f"; break
    done < <(find "$TEST_MEDIA_DIR" -maxdepth 1 -type f \
        \( -iname "*.mp3" -o -iname "*.m4a" -o -iname "*.mp4" \
        -o -iname "*.wav" -o -iname "*.flac" -o -iname "*.ogg" \) \
        -size "-$TEST_MEDIA_MAX_SIZE" | sort)

    if [[ -z "$new_media" ]]; then
        as_record SKIP "new upload post-upgrade" "no suitable media in $TEST_MEDIA_DIR"
        return 0
    fi

    local fid
    if ! fid=$(ac_upload_file "$new_media"); then
        as_record FAIL "new upload accepted post-upgrade" "$(basename "$new_media")"
        return 0
    fi
    as_record PASS "new upload accepted post-upgrade" "$(basename "$new_media") uuid=$fid"
    # Recorded so phase 15's R-5 can assert this POST-backup file is ABSENT
    # after a restore to the pre-upgrade backup — a restore that leaves it
    # merged rather than replaced.
    echo "$fid" >"$TEST_ROOT/post-upgrade-new-file-id.txt"

    # The real proof: a task queued AFTER the upgrade runs to completion under
    # the new image. This is what exercises the workers, the ASR stack and the
    # post-migration INSERT path.
    if ac_wait_for_file_status "$fid" 1800; then
        as_record PASS "NEW transcription completed on upgraded stack" "$fid"
    else
        as_record FAIL "NEW transcription completed on upgraded stack" \
            "file $fid did not reach completed within 1800s"
        return 0
    fi

    local seg_count
    seg_count=$(ac_segment_count "$fid")
    as_assert_ge "NEW transcript has segments" "$seg_count" 1
    ac_upload_test_video 1800 "upgraded stack" # fc_check_thumbnail judges the TO image's FFmpeg on it

    # Which engine actually diarized this file? "completed" above proves nothing on its own, so
    # the per-file verdict below reads the file's diarization_provider (issue #670). This check
    # is deliberately only on the UPGRADED (TO) side: phase 05's seed upload runs against the
    # FROM release, which predates the engine. The engine's model readiness is asserted before
    # this point (ac_wait_for_engine_ready).
    #
    # Engine readiness is asserted before the upload (ac_wait_for_engine_ready); this adds
    # the independent half: no restarts, and on a GPU deployment the engine process holds
    # device memory. Aimed at THIS scenario's own compose project (GR_SCENARIO_PROJECT),
    # never the developer's dev stack. Wrapped in `if`, never called bare: it exits
    # non-zero on FAIL (1) and NOT MEASURED (4) and this script runs under
    # `set -euo pipefail` (issues #617/#618).
    if [[ "$TEST_USE_GPU" == "true" ]]; then
        local engine_smoke_rc=0 engine_smoke_out=""
        if engine_smoke_out=$("$REPO_ROOT/scripts/engine/engine-smoke.sh" --json \
            --project "$GR_SCENARIO_PROJECT" 2>&1); then
            engine_smoke_rc=0
        else
            engine_smoke_rc=$?
        fi
        case "$engine_smoke_rc" in
            0) as_record PASS "engine ready, verified and GPU-resident on upgraded stack (engine-smoke.sh)" ;;
            4) as_record SKIP "engine GPU residency" "NOT MEASURED: $engine_smoke_out" ;;
            *) as_record FAIL "engine ready, verified and GPU-resident" "$engine_smoke_out" ;;
        esac
    fi

    # Verdict is per-file (issue #706's diarization_provider column) and
    # keyed to THIS file's own uuid, not a whole-worker-log grep in a
    # 30-minute window — this is the TO (post-upgrade) side, which always
    # ships #706, so the DB path is expected to answer every time; the
    # log-fallback branches below exist only as a defensive net, not the
    # expected path here (see ac_diar_engine_verdict's header for why the
    # FROM side is never checked this way at all).
    # This is the TO (post-upgrade) side, which — per ac_diar_engine_verdict's own
    # header and the phase-11 comment above — always ships #706's
    # diarization_provider column. The genuine old-stack case the function's log
    # fallback exists for is the FROM side, which this check deliberately never
    # runs against. So on THIS side a `:log` verdict is never the legitimate
    # old-schema case either, and `native:log` must not get an unqualified PASS —
    # an unscoped 30-minute log grep can report PASS from an unrelated earlier
    # job/phase, which is exactly the false-pass hole #706 closed (issue #707).
    local diar_verdict diar_verdict_source
    diar_verdict=$(ac_diar_engine_verdict "$fid" "opentranscribe-celery-worker" "30m")
    diar_verdict_source="${diar_verdict#*:}"
    case "$diar_verdict" in
        native:db | engine:db)
            as_record PASS "native diarizer served the post-upgrade file ($fid, source=$diar_verdict_source)"
            ;;
        native:log)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "verdict=native:log — an unscoped legacy worker-log grep, not the per-file diarization_provider column. The upgraded (TO) stack should always carry that column; a :log result here means the DB-backed check was unavailable, not that diarization succeeded, and may reflect an unrelated job from an earlier phase of this same run. Never trusted as a pass (issue #707)"
            ;;
        pyannote:db)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "media_file.diarization_provider=pyannote — PyAnnote served this job (direct config or a silent native fallback) after the upgrade"
            ;;
        fallback:log)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "worker log shows a 'falling back to PyAnnote' line — the sidecar degraded silently after the upgrade (no diarization_provider column on this API; legacy log-based check)"
            ;;
        none:db)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "media_file.diarization_provider is NULL after completion on the upgraded stack — diarization never resolved a provider"
            ;;
        error:request)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "ac_diar_engine_verdict's request to /api/files/$fid failed or returned unparseable JSON (verdict=error:request) on the upgraded stack — this is a request failure, not evidence the diarization_provider column is absent, and is never silently downgraded to the log fallback"
            ;;
        absent:none)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "file record unreachable and opentranscribe-celery-worker is not running on the upgraded stack"
            ;;
        unknown:db | unknown:log)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "could not determine which engine served this job on the upgraded stack (verdict=$diar_verdict)"
            ;;
        *)
            as_record FAIL "native diarizer served the post-upgrade file ($fid)" \
                "unrecognized verdict from ac_diar_engine_verdict: $diar_verdict"
            ;;
    esac

    # And the new content must be reachable through search — proving the
    # upgraded stack INDEXED it, not merely stored it.
    local new_hits=0 waited=0
    while [ "$waited" -lt 300 ]; do
        new_hits=$(ac_search "the" 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(d.get("total_results") or len(d.get("results") or d.get("hits") or []))
' 2>/dev/null || echo 0)
        [ "$new_hits" -ge 1 ] && break
        sleep 10
        waited=$((waited + 10))
    done
    as_assert_ge "NEW content indexed and searchable post-upgrade" "$new_hits" 1
}

phase_11b_feature_checks() {
    # --only-rollback resumes at phase 12 on a TEST_ROOT that finished phase 11; this phase may not
    # have run there, and by then the stack may already have been rolled back and forward. The
    # checks (one of them an irreversible purge) belong to the forward path only.
    if ((ONLY_ROLLBACK == 1)); then
        TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
        export TEST_REPORT_FILE
        as_record SKIP "v0.6.0 feature checks (phase 11b)" "--only-rollback resumes after the forward path"
        return 0
    fi
    API_BASE="${API_BASE:-http://localhost:${TEST_BACKEND_PORT}/api}"
    export API_BASE
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE

    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" || {
        as_record FAIL "login to upgraded stack for the v0.6.0 feature checks"
        return 0
    }
    # Forward path only, BEFORE the rollback tail: the purge in here is irreversible by design.
    # The FROM checkout's backend dir: lets the feature checks tell which migrations this upgrade
    # actually runs (a check for a migration FROM already shipped is recorded N/A, not judged).
    FC_FROM_BACKEND_DIR="$TEST_ROOT/worktree-${FROM_VERSION}/backend"
    export FC_FROM_BACKEND_DIR FROM_VERSION
    fc_run_all upgrade \
        "$TEST_ROOT/snapshots/before/speaker_display_names.txt" \
        "$TEST_ROOT/snapshots/after/speaker_display_names.txt" \
        "$TEST_ROOT/snapshots/before/row_counts.txt" \
        "$TEST_ROOT/snapshots/after/row_counts.txt" \
        "$TEST_ROOT/snapshots/after/v448_tasks.txt"
}

phase_12_assert_rollback_precondition() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE

    # Cheap, and it is what makes phase 16's `--rollback` possible at all
    # (issue #598 §2.4): a bare `update` never wrote this, so a --rollback
    # invoked at the end of this scenario used to exit 1 with "no previous
    # version recorded". Phase 08's real `update --version` writes it.
    local env_file="$TEST_ROOT/after/.env"
    local prev_tag current_tag
    # prev_tag reads a commented-out marker line (`^# *KEY=`), which is not a real
    # dotenv key -- python-dotenv (and read_env_value) would never see it, so this
    # one deliberately keeps its own grep rather than gaining a second helper
    # parameter for a single caller.
    # Two separate aborts removed here, both of the #617/#618 silent-truncation family and
    # both reached through the SAME `set -euo pipefail` assignment:
    #   1. `| head -1` exits after the first line, so a .env carrying more than one commented
    #      marker leaves `tr` with SIGPIPE (141) -> pipefail -> the assignment kills the script.
    #   2. With NO marker at all, `grep` exits 1, pipefail makes the pipeline 1, and the
    #      assignment kills the script BEFORE the very next line's `${prev_tag:-<absent>}` --
    #      i.e. the assertion is written to report absence and could never actually do it.
    # `cut`/`tr` read to EOF, so trimming in-shell leaves no early-exiting reader.
    prev_tag="$(grep -E '^# *OT_PREVIOUS_IMAGE_TAG=' "$env_file" 2>/dev/null | cut -d= -f2 | tr -d ' "' || true)"
    prev_tag="${prev_tag%%$'\n'*}"
    # python-dotenv, not grep/cut (issue #590).
    current_tag="$(python3 "$SCRIPT_DIR/../lib/env_reader.py" "$env_file" OT_IMAGE_TAG)"
    as_assert_eq "rollback precondition: # OT_PREVIOUS_IMAGE_TAG recorded as FROM" "$FROM_VERSION" "${prev_tag:-<absent>}"
    as_assert_eq "rollback precondition: OT_IMAGE_TAG now pinned to TO" "$LOCAL_IMAGE_TAG" "${current_tag:-<absent>}"

    if [[ "$ROLLBACK_REHEARSAL" != "1" ]]; then
        as_record SKIP "backup/restore + update --rollback tail (phases 13-17)" \
            "ROLLBACK_REHEARSAL=0 / --no-rollback"
    fi
}
