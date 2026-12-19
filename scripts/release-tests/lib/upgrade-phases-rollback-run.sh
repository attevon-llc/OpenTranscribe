#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: phases 16-17: rollback and assert, roll forward again.
# Defines functions only (plus the shared state the phases read); needs the caller's variables and libs.

# The caller runs under these options; restating them lets shellcheck see that errexit is on here.
set -euo pipefail

phase_16_rollback_and_assert() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    if [[ "${ROLLBACK_INJECT_FAULT:-}" == "truncate" ]]; then
        as_record SKIP "B-1..B-8: update --rollback" \
            "ROLLBACK_INJECT_FAULT=truncate: phase 15 already proved the corruption is caught (R-2/R-8 FAILed); the database is NOT empty (the truncated dump replays with exit 0 and partial data — see phase 15's comment), so continuing to roll images back onto known-corrupt fixture data would only carry it forward without exercising anything --rollback-specific"
        # R-3/R-4/R-5 (issue #610) now live in THIS phase, not phase 15 — without an
        # explicit record here, this early return would silently drop three
        # assertions from the fault-injection run instead of skipping them visibly.
        as_record SKIP "R-3: deleted file restored" "ROLLBACK_INJECT_FAULT=truncate: phase 16 (which now runs R-3/R-4/R-5) was itself skipped, see above"
        as_record SKIP "R-4: speaker rename reverted" "ROLLBACK_INJECT_FAULT=truncate: phase 16 (which now runs R-3/R-4/R-5) was itself skipped, see above"
        as_record SKIP "R-5: post-backup upload absent" "ROLLBACK_INJECT_FAULT=truncate: phase 16 (which now runs R-3/R-4/R-5) was itself skipped, see above"
        return 0
    fi

    rb_cross_topology_tail_not_applicable && return 0 # phase 14b asserted the refusal instead

    local stage_rollback="$TEST_ROOT/rollback"
    pushd "$stage_rollback" >/dev/null
    gr_log "running './opentranscribe.sh update --rollback' (real user recovery path)"
    local rollback_output rollback_rc=0
    rollback_output="$(./opentranscribe.sh update --rollback 2>&1)" || rollback_rc=$?
    echo "$rollback_output" >"$TEST_ROOT/rollback-output.txt"
    popd >/dev/null

    as_assert_eq "B-1: update --rollback exits 0" "0" "$rollback_rc"

    local env_tag
    # python-dotenv, not grep/cut (issue #590).
    env_tag="$(python3 "$SCRIPT_DIR/../lib/env_reader.py" "$stage_rollback/.env" OT_IMAGE_TAG)"
    as_assert_eq "B-2: staged .env now pins OT_IMAGE_TAG to FROM" "$FROM_VERSION" "$env_tag"

    as_assert "B-3: rollback warns about the one-way migration chain" \
        '[[ "$rollback_output" == *"ONE-WAY"* ]]'
    as_assert "B-3: rollback tells the operator to restore a pre-upgrade backup" \
        '[[ "$rollback_output" == *backup* ]]'

    # B-4: EVERY APP-OWNED opentranscribe-* container resolves :$FROM_VERSION,
    # enumerated from `docker ps` — not a hardcoded service list (the same
    # drift class test_every_prod_service_image_is_tag_pinnable guards
    # statically). Scoped to images from the davidamacey/opentranscribe-*
    # Docker Hub repo (backend/frontend/celery-*/flower/docs — every service
    # that resolves `${OT_IMAGE_TAG:-latest}` in deploy/compose/docker-compose.prod.yml), NOT
    # every container whose NAME starts with opentranscribe-: postgres,
    # opensearch, minio, and redis also get that container_name prefix (see
    # docker-compose.yml) but are third-party infra images with their own
    # independent version pins (postgres:17.12-alpine etc.) that never move
    # per OpenTranscribe release — checking them against FROM_VERSION was
    # always going to fail regardless of whether the rollback worked.
    local mismatched=() app_containers=() cname image
    while IFS= read -r cname; do
        [[ -n "$cname" ]] || continue
        image="$(docker inspect "$cname" --format '{{.Config.Image}}' 2>/dev/null || echo "")"
        case "$image" in
            davidamacey/opentranscribe-*)
                app_containers+=("$cname")
                case "$image" in
                    *":${FROM_VERSION}") ;;
                    *) mismatched+=("$cname=$image") ;;
                esac
                ;;
            *) ;; # third-party infra image, not app-versioned — see comment above
        esac
    done < <(printf '%s\n%s\n' \
        "$(docker ps --format '{{.Names}}' --filter 'name=^opentranscribe-')" \
        "$(docker ps --format '{{.Names}}' \
            --filter 'label=com.docker.compose.project=opentranscribe' \
            --filter 'label=com.docker.compose.service=ot-engine')" |
        sed '/^$/d' | sort -u)
    # `ot-engine` has no `container_name`, so its default compose name
    # (`opentranscribe-ot-engine-<n>`, since this rehearsal pins
    # COMPOSE_PROJECT_NAME=opentranscribe) already matches the name filter above in THIS
    # rehearsal — the extra project-label filter is defense-in-depth against that pin ever
    # changing, since the engine runs `davidamacey/opentranscribe-engine` and is exactly the kind of app-versioned container this loop must not miss.

    # #619's own root cause, guarded against here: with ZERO app containers running,
    # `mismatched` is trivially empty and the assertion below PASSES having checked
    # nothing at all. Assert containers actually exist BEFORE trusting an empty
    # mismatch list.
    if ((${#app_containers[@]} == 0)); then
        gr_warn "B-4: no app-owned opentranscribe-* containers found via docker ps — $(docker ps --format '{{.Names}}\t{{.Image}}' 2>/dev/null | tr '\n' '; ')"
    fi
    as_assert "B-4a: app-owned opentranscribe-* containers are running at all" \
        '(( ${#app_containers[@]} > 0 ))'
    as_assert "B-4a: backend and frontend containers are present" \
        '[[ " ${app_containers[*]} " == *" opentranscribe-backend "* && " ${app_containers[*]} " == *" opentranscribe-frontend "* ]]'
    as_assert "B-4: every app-owned opentranscribe-* image resolves :${FROM_VERSION}" \
        '(( ${#mismatched[@]} == 0 ))'
    [[ ${#mismatched[@]} -gt 0 ]] && gr_warn "app images not on ${FROM_VERSION}: ${mismatched[*]}"

    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    ac_wait_for_health 900

    # B-5 assumes the FROM image can even answer /api/version -- it can't for
    # any FROM predating v0.5.0. The endpoint itself (commit 5d4f9164) and the
    # ARG APP_VERSION build-arg contract it depends on (commit c8a332e8) were
    # both added IN v0.5.0. Measured directly: v0.4.1's worktree has no
    # backend/app/api/endpoints/system/version.py and no ARG line in Dockerfile.prod, (move-map: keep)
    # and the phase-06 `before` snapshot (captured from the live FROM stack,
    # before any upgrade ran) already recorded {"version":"unavailable"} --
    # so this was never about the rollback, the route is simply a 404 on that
    # image. Gate on a capability derived from the FROM worktree rather than
    # hardcoding a version cutoff, matching R-6/R-7/ver_alembic_head's own
    # "derive, don't hardcode" discipline. This self-heals for the next
    # release (v0.5.0 -> v0.6.0): FROM will then ship both, and the else
    # branch runs unmodified.
    local from_worktree="$TEST_ROOT/worktree-${FROM_VERSION}"
    local from_has_endpoint=false from_has_buildarg=false
    ver_tree_has_version_endpoint "$from_worktree" && from_has_endpoint=true
    grep -qE '^ARG[[:space:]]+APP_VERSION' "$from_worktree/backend/Dockerfile.prod" 2>/dev/null &&
        from_has_buildarg=true

    if [[ "$from_has_endpoint" != true ]]; then
        as_record SKIP "B-5: /api/version reports FROM after rollback" \
            "${FROM_VERSION} predates the /api/version endpoint (added in v0.5.0, commit 5d4f9164) -- the published image has no such route and cannot be changed retroactively. B-4 already proves every running app image resolves :${FROM_VERSION}."
        as_record SKIP "B-5: /api/version is not 'unknown' (build-arg contract)" \
            "same reason"
        # Positive proof the running binary really is the old one: a TO image
        # would answer 200, not 404.
        #
        # No -f: it makes curl treat the (expected, correct) 404 as a
        # request FAILURE and exit non-zero -- but -w's write-out has
        # already printed "404" to stdout by then, so the `|| echo "000"`
        # fallback this used to have would ALSO fire and get concatenated
        # onto it, producing the literal string "404000". Measured live.
        local version_status
        # An unreachable API is exactly what this assertion exists to catch; a bare
        # assignment kills the phase before it can report it.
        version_status="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$API_BASE/version" 2>/dev/null)" || version_status=""
        as_assert_eq "B-5: /api/version 404s on a FROM image predating the endpoint" "404" "${version_status:-000}"
    elif [[ "$from_has_buildarg" != true ]]; then
        as_record SKIP "B-5: /api/version reports FROM after rollback" \
            "${FROM_VERSION}'s Dockerfile.prod has no ARG APP_VERSION (added in v0.5.0, commit c8a332e8) -- the published image reports 'unknown' by construction"
        as_record SKIP "B-5: /api/version is not 'unknown' (build-arg contract)" "same reason"
    else
        local running_version
        running_version="$(curl -fsS --max-time 10 "$API_BASE/version" 2>/dev/null |
            grep -o '"version"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | cut -d'"' -f4 || echo "")"
        # De-vacuum: an empty response must not satisfy the "not unknown" check below.
        as_assert "B-5: /api/version returned a version field" '[[ -n "$running_version" ]]'
        as_assert_eq "B-5: /api/version reports FROM after rollback" \
            "$FROM_VERSION" "$(ver_normalize "${running_version:-none}" 2>/dev/null || echo "${running_version:-none}")"
        as_assert_ne "B-5: /api/version is not 'unknown' (build-arg contract)" "unknown" "${running_version:-none}"
    fi

    local login_ok=false
    if ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD"; then
        login_ok=true
        as_record PASS "B-6: login succeeds — the FROM image serves the restored FROM database"

        local files_json file_count expected_count
        files_json="$(ac_list_files 2>/dev/null || echo '{}')"
        file_count="$(echo "$files_json" | python3 -c '
import sys, json
d = json.load(sys.stdin)
items = d.get("files") if isinstance(d, dict) else d
items = items if isinstance(items, list) else (d.get("items") if isinstance(d, dict) else [])
print(len(items or []))
' 2>/dev/null || echo -1)"
        expected_count="$(python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
items = d.get("files") if isinstance(d, dict) else d
items = items if isinstance(items, list) else (d.get("items") if isinstance(d, dict) else [])
print(len(items or []))
' "$TEST_ROOT/snapshots/before/files.json" 2>/dev/null || echo -2)"
        as_assert_eq "B-6: GET /api/files returns exactly the pre-upgrade file set" "$expected_count" "$file_count"

        # B-7: transcript text/timing for every seeded file matches the
        # pre-upgrade snapshot EXACTLY (not merely a prefix, unlike phase 10's
        # forward-upgrade check — a rollback claims to reproduce the pre-backup
        # state, not extend it).
        local fid pre_transcript post_transcript
        while IFS= read -r fid; do
            [[ -n "$fid" ]] || continue
            pre_transcript="$TEST_ROOT/snapshots/before/transcript-$fid.json"
            [[ -s "$pre_transcript" ]] || continue
            # Under TEST_ROOT beside its "before" twin, not a bare mktemp an interrupted run
            # orphans in /tmp (issue #1195); TEST_ROOT goes with --cleanup.
            mkdir -p "$TEST_ROOT/snapshots/after"
            post_transcript="$TEST_ROOT/snapshots/after/transcript-$fid.json"
            ac_get_segments "$fid" >"$post_transcript" 2>/dev/null || true
            local detail
            detail=""
            if detail="$(python3 "$LIB_DIR/transcript-compare.py" exact "$pre_transcript" "$post_transcript")"; then
                as_record PASS "B-7: transcript for file $fid matches the pre-upgrade snapshot exactly"
            else
                as_record FAIL "B-7: transcript for file $fid matches the pre-upgrade snapshot exactly" "$detail"
            fi
            rm -f "$post_transcript"
        done <"$TEST_ROOT/seeded-file-ids.txt"
    else
        as_record FAIL "B-6: login to the rolled-back stack"
    fi

    # R-3/R-4/R-5 (issue #610), relocated here from phase 15: these assert that data a
    # restore brought back is visible THROUGH THE APPLICATION, and per phase 15's R-13,
    # nothing was up there to serve it any more — restore now leaves the app stopped on
    # purpose. The application that should serve a FROM-schema database is the FROM
    # image, i.e. THIS phase, after `update --rollback` has put it in front of the
    # restored database — not whatever was running when phase 15's restore ran. Before
    # this fix these ran in phase 15 and passed only because the STILL-RUNNING TO image
    # force-migrated the restored data into a shape it could read — green BECAUSE of
    # the bug, not despite it. Reuses B-6's own login rather than logging in twice.
    if [[ "$login_ok" == true ]]; then
        # R-3: the file deleted in phase 14 is back, addressable via the API.
        local deleted_fid
        deleted_fid="$(cat "$TEST_ROOT/damage-deleted-file-id.txt" 2>/dev/null || echo "")"
        if [[ -n "$deleted_fid" ]]; then
            local code
            code="$(curl -o /dev/null -s -w '%{http_code}' -H "Authorization: Bearer ${API_TOKEN:-}" "$API_BASE/files/$deleted_fid")"
            as_assert_http "R-3: file deleted in phase 14 is back, addressable via the API" 200 "$code"
        else
            as_record SKIP "R-3: deleted file restored" "no deleted-file id recorded (phase 14's damage step was skipped)"
        fi

        # R-4: the renamed speaker has its old name back.
        if [[ -f "$TEST_ROOT/damage-speaker.txt" ]]; then
            local sp_uuid sp_old sp_new current_name
            {
                read -r sp_uuid
                read -r sp_old
                read -r sp_new
            } <"$TEST_ROOT/damage-speaker.txt"
            current_name="$(ac_curl "$API_BASE/speakers/$sp_uuid" 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(d.get("name") or (d.get("speaker") or {}).get("name", ""))
' 2>/dev/null || echo "")"
            as_assert_eq "R-4: renamed speaker has its pre-damage name" "$sp_old" "$current_name"
            [[ "$current_name" == "$sp_new" ]] && gr_warn "speaker still carries the phase-14 damage name ($sp_new) — the restore left it in place"
        else
            as_record SKIP "R-4: speaker rename reverted" "no speaker was renamed in phase 14"
        fi

        # R-5: the phase-11 POST-backup upload is ABSENT — a restore that leaves
        # it is a merge, not a replace. This is the assertion that fails under a
        # `--clean`-only fix (issue #598 §3).
        if [[ -f "$TEST_ROOT/post-upgrade-new-file-id.txt" ]]; then
            local post_fid post_code
            post_fid="$(cat "$TEST_ROOT/post-upgrade-new-file-id.txt")"
            post_code="$(curl -o /dev/null -s -w '%{http_code}' -H "Authorization: Bearer ${API_TOKEN:-}" "$API_BASE/files/$post_fid")"
            as_assert_http "R-5: post-backup upload (phase 11) is ABSENT after restore" 404 "$post_code"
        else
            as_record SKIP "R-5: post-backup upload absent" "phase 11 recorded no new-file id (skipped or no suitable media?)"
        fi
    else
        as_record SKIP "R-3: deleted file restored" "login to the rolled-back stack failed, see B-6"
        as_record SKIP "R-4: speaker rename reverted" "login to the rolled-back stack failed, see B-6"
        as_record SKIP "R-5: post-backup upload absent" "login to the rolled-back stack failed, see B-6"
    fi

    # B-8: nothing above waits for the FROM image's frontend container
    # specifically (only the backend, via ac_wait_for_health above) — wait for
    # it to answer before checking it, then guard the actual check too so any
    # curl failure here is recorded as a FAIL rather than crashing the whole
    # script under set -e (issue #618, same class as #617's
    # dbs_diff_fingerprints crash).
    local frontend_url="http://localhost:${TEST_FRONTEND_PORT}/"
    ac_wait_for_frontend "$frontend_url" 900 || true
    local frontend_code
    if frontend_code="$(curl -o /dev/null -s -w '%{http_code}' "$frontend_url")"; then
        as_assert_http "B-8: frontend reachable on the FROM image" 200 "$frontend_code"
    else
        as_record FAIL "B-8: frontend reachable on the FROM image" "curl failed to reach $frontend_url"
    fi
}

phase_17_roll_forward_again() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    if [[ "${ROLLBACK_INJECT_FAULT:-}" == "truncate" ]]; then
        as_record SKIP "F-1..F-5: roll forward again" \
            "ROLLBACK_INJECT_FAULT=truncate — phase 16 was itself skipped (see its own reason); nothing to roll forward from"
        return 0
    fi

    local stage_rollback="$TEST_ROOT/rollback"
    pushd "$stage_rollback" >/dev/null
    gr_log "running './opentranscribe.sh update --version ${LOCAL_IMAGE_TAG}' again (recovery loop: roll back -> investigate -> re-upgrade)"
    ./opentranscribe.sh update --version "$LOCAL_IMAGE_TAG" || gr_die "recovery re-upgrade failed"
    popd >/dev/null

    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    ac_wait_for_health 900
    as_record PASS "F-1: health reached within the 900s budget after the recovery re-upgrade"

    local pg="opentranscribe-postgres"
    local post_head expected_head
    # Same guard as restored_head: an unreadable alembic_version must become an empty
    # value this phase can report, not a silent abort.
    post_head="$(docker exec "$pg" psql -tA -U postgres opentranscribe -c "SELECT version_num FROM alembic_version;" 2>/dev/null | tr -d '[:space:]')" || post_head=""
    expected_head="$(ver_alembic_head "$REPO_ROOT/backend")"
    as_assert_eq "F-2: alembic head re-migrated to the current head" "$expected_head" "$post_head"

    local running_version
    running_version="$(curl -fsS --max-time 10 "$API_BASE/version" 2>/dev/null |
        grep -o '"version"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | cut -d'"' -f4 || echo "")"
    as_assert_eq "F-3: /api/version reports TO after the recovery re-upgrade" \
        "$TO_VERSION" "$(ver_normalize "${running_version:-none}" 2>/dev/null || echo "${running_version:-none}")"

    # F-4: the restored data survived a SECOND migration. alembic_version is
    # deliberately excluded from the comparison — it is SUPPOSED to differ
    # (FROM head before, TO head now); that is schema advancement, not damage.
    #
    # But excluding alembic_version is necessary, not sufficient: dbs_fingerprint
    # hashes the WHOLE row, and TO's schema added 15 columns to media_file
    # between v0.4.1 (61 columns) and v0.5.0 (76). Adding a column changes
    # every row's t::text with zero stored values touched, so the plain
    # dbs_diff_fingerprints comparison below always "failed" once the schema
    # advanced — measured: restricting the comparison to the 61 columns that
    # existed when `before` was captured reproduces that exact digest
    # (01ce171b86eecd9a6a8e0a0830016251) against this same recovered database,
    # proving the data survived byte-for-byte. Scoped to media_file
    # deliberately, not widened to the other fingerprinted tables:
    # tag.normalized_name is a SHARED column the upgrade legitimately
    # backfills (NULL -> a computed value on the seeded system tags), so an
    # unrestricted or column-restricted diff on `tag` would still show a
    # real, expected change that is not damage either way.
    dbs_fingerprint "$pg" postgres opentranscribe "$TEST_ROOT/snapshots/recovered/db-fingerprint"

    # F-4: the recovery preserved exactly the rows the ROLLBACK restored.
    #
    # ⚠️ Neither whole-table digest oracle works here, and both were tried on 2026-09-07:
    #   * vs the PRE-upgrade snapshot — fails on any migration that legitimately rewrites a
    #     FROM-era value. media_file.status normalises "COMPLETED" -> "completed" between
    #     v0.3.3 and v0.5.0, so this reported recovery damage for a migration doing its job.
    #   * vs the POST-upgrade snapshot — fails because the rollback is SUPPOSED to lose data.
    #     File 3 (uploaded after the backup) is present post-upgrade and correctly absent
    #     after recovery; R-5 asserts that absence deliberately.
    # A digest cannot separate "a migration rewrote a value" from "a row went missing", which
    # is the only thing this check actually cares about. So compare IDENTITY instead: the set
    # of (id, filename) the recovery ended with must equal the set the restore produced.
    # Migrations may rewrite values freely; losing or inventing a row is the real failure.
    local restored_ids="$TEST_ROOT/snapshots/restored/media_files.txt"
    if [[ ! -s "$restored_ids" ]]; then
        as_record FAIL "F-4: recovery preserved exactly the rows the rollback restored" \
            "the restored row list was never captured, so there is nothing to compare against — NOT evidence about the recovery"
    else
        local recovered_ids="$TEST_ROOT/snapshots/recovered/media_files.txt"
        mkdir -p "$TEST_ROOT/snapshots/recovered"
        docker exec "$pg" psql -tA -F'|' -U postgres opentranscribe \
            -c "SELECT id, filename FROM media_file ORDER BY id;" >"$recovered_ids" 2>/dev/null ||
            : >"$recovered_ids"
        # Compare ids+filenames only. `status` deliberately excluded: the restored snapshot
        # records it in the FROM release's casing and the roll-forward normalises it.
        if diff -q <(cut -d'|' -f1,2 "$restored_ids" | sort) \
            <(cut -d'|' -f1,2 "$recovered_ids" | sort) >/dev/null 2>&1; then
            as_record PASS "F-4: recovery preserved exactly the rows the rollback restored"
        else
            as_record FAIL "F-4: recovery preserved exactly the rows the rollback restored" \
                "row set differs. restored-only/recovered-only: $(diff <(cut -d'|' -f1,2 "$restored_ids" | sort) <(cut -d'|' -f1,2 "$recovered_ids" | sort) | tr '\n' ' ' | head -c 200)"
        fi
    fi

    # F-5: hybrid search returns hits (reindex recovered).
    #
    # ⚠️ RE-AUTHENTICATE FIRST. The last login was B-6's, against the ROLLED-BACK stack;
    # phase 17 has since restarted the whole app on the TO image, so that session is stale.
    # Without this the probe gets a 401, the JSON parse fails, and `hits` lands on 0 — so
    # F-5 was reporting "search returned no hits" when what it had actually measured was
    # "my old session is no longer valid". Measured 2026-09-07 on the v0.3.3 hop:
    # OpenSearch held transcript_chunks=50 / transcripts=1 at the moment F-5 claimed zero.
    if ! ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD"; then
        as_record FAIL "F-5: hybrid search returns hits after recovery" \
            "could not log in to the rolled-forward stack, so search was never exercised — this is an AUTH failure, not an empty index"
    else
        local hits=0 waited=0 search_raw="" search_rc=0
        while [ "$waited" -lt 300 ]; do
            # Keep the raw body: "the call failed" and "the call returned zero results" are
            # different findings and must not collapse into the same 0.
            search_raw="$(ac_search "the" 2>&1)" || search_rc=$?
            hits="$(printf '%s' "$search_raw" | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    print("PARSE_ERROR"); raise SystemExit(0)
print(d.get("total_results") or len(d.get("results") or d.get("hits") or []))
' 2>/dev/null)" || hits=""
            [[ "$hits" =~ ^[0-9]+$ ]] && [ "$hits" -ge 1 ] && break
            sleep 10
            waited=$((waited + 10))
        done
        if [[ "$hits" =~ ^[0-9]+$ ]]; then
            as_assert_ge "F-5: hybrid search returns hits after recovery" "$hits" 1
        else
            as_record FAIL "F-5: hybrid search returns hits after recovery" \
                "the search call did not return parseable JSON (rc=${search_rc}, parsed='${hits}'); first 200 chars of the response: $(
                    search_head=${search_raw:0:200}
                    printf '%s' "${search_head//$'\n'/ }"
                )"
        fi
    fi

    gr_log "recovery complete — stack is back at TO=${TO_VERSION}, matching the scenario's leave-behind contract"
}
