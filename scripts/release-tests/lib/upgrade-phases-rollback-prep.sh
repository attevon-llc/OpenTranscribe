#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: phases 13-15 of the rollback tail: stage the rollback tree, damage the database, restore and assert.
# Defines functions only (plus the shared state the phases read); needs the caller's variables and libs.

# The caller runs under these options; restating them lets shellcheck see that errexit is on here.
set -euo pipefail

# ─── Phases 13-17: the backup/restore + update --rollback tail (issue #598) ─
#
# Everything up to phase 12 proves the FORWARD path: real data survives a real
# migration. Nothing above it ever exercised the documented recovery path —
# opentranscribe.sh backup/restore and `update --rollback` — which is exactly the
# thing a user reaches for in an actual emergency. These phases restore the
# phase 06b backup over damage inflicted through the real API, then run the
# real `update --rollback`, and assert the FROM image serves the restored FROM
# database through its real API — not merely that commands exited 0.
phase_13_stage_rollback_tree() {
    local stage_after="$TEST_ROOT/after"
    local stage_rollback="$TEST_ROOT/rollback"
    mkdir -p "$stage_rollback"

    # Same compose set as the after-stack, but WITHOUT cp_pin_image_tag's
    # hardcoded per-service pins. Those pin backend/frontend/9 celery services
    # to $LOCAL_IMAGE_TAG literally, so `update --rollback`'s .env rewrite
    # would move only the services outside that list (docs + 3 GPU worker
    # variants) and produce a mixed-version stack — a rollback rehearsal that
    # mostly did not roll back. deploy/compose/docker-compose.prod.yml already resolves
    # every service through ${OT_IMAGE_TAG:-latest}
    # (test_every_prod_service_image_is_tag_pinnable guards this statically),
    # so removing the pins here is what a real deployment does, not a
    # workaround. This means the tail rehearses the `update-full` variant (new
    # compose + old images moving via .env alone) rather than plain `update`.
    # ⚠️ Copy EVERY overlay the after-stack had, not a hand-listed pair. The rollback
    # stack must be able to address every service the stack it is replacing created —
    # `get_compose_files()` can only include an overlay that is present in this
    # directory, and `docker compose down` can only stop a service some file defines.
    #
    # Measured 2026-09-07: this staged docker-compose.{yml,prod.yml,gpu.yml} only, so
    # docker-compose.diar-native.yml was absent, `down` left
    # opentranscribe-diar-native-1 running, and `update --rollback` exited 1 with
    # "Teardown failed and 1 container(s) remain" — failing B-1 and cascading into
    # both B-4a assertions. Same enumeration trap as cp_inject_labels_all's.
    local overlay
    while IFS= read -r overlay; do
        mkdir -p "$stage_rollback/$(dirname "$overlay")"
        cp "$stage_after/$overlay" "$stage_rollback/$overlay"
    done < <(cp_compose_files "$stage_after")
    # prod.yml comes from the REPO, deliberately overriding the after-stack copy: the
    # rollback rehearses `update-full` (new compose + old images via .env alone), so it
    # needs the CURRENT prod file with its ${OT_IMAGE_TAG} indirection intact.
    cp "$REPO_ROOT/deploy/compose/docker-compose.prod.yml" "$stage_rollback/deploy/compose/docker-compose.prod.yml"

    # Same fix as phase 07's $stage_after (issue #909bfc17): deploy/compose/docker-compose.prod.yml
    # declares `build: context: ./docs-site` for the docs service. With pull_policy
    # forced to never below and no local docs-site/ to build from, `docker compose up`
    # fails to prepare the docs build context. Unlike the after-stack case — where a
    # stale docs container was already running and the build failure only meant its
    # own upgrade was silently skipped — phase 15's restore has already stopped the
    # WHOLE app (issue #610), so here there is nothing to fall back to: the single
    # `docker compose up` batch covering frontend + celery workers + flower + docs
    # aborts entirely on the docs build failure and NONE of them start (issue #618) —
    # not just docs. A real user always has docs-site/ in their checkout; only this
    # staged rehearsal tree needs it copied in explicitly.
    cp_stage_docs_context "$REPO_ROOT/docs-site" "$stage_rollback/docs-site"

    cp_inject_labels_all "$stage_rollback" "$TEST_LABEL"
    cp_force_pull_policy "$stage_rollback/deploy/compose/docker-compose.prod.yml" never
    # The copy loop above is deliberately unconditional, so the GPU overlay must be
    # REMOVED here in CPU mode rather than merely not copied — otherwise a --cpu
    # rehearsal would silently roll back onto a GPU stack.
    if [[ "$TEST_USE_GPU" != "true" ]]; then
        rm -f "$stage_rollback/deploy/compose/docker-compose.gpu.yml"
    fi
    cp "$REPO_ROOT/opentranscribe.sh" "$stage_rollback/opentranscribe.sh"
    chmod +x "$stage_rollback/opentranscribe.sh"
    cp "$stage_after/.env" "$stage_rollback/.env"

    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    {
        echo ""
        echo "## Rollback rehearsal scope"
        echo ""
        echo "The staged rollback tree removes \`cp_pin_image_tag\`'s hardcoded"
        echo "per-service image pins, so phases 13-17 rehearse the \`update-full\`"
        echo "variant (new compose + old images move via \`.env\` alone) rather"
        echo "than plain \`update\` (old compose, only \`OT_IMAGE_TAG\` moves) —"
        echo "deliberately: it is both the more common upgrade path and the one"
        echo "an unpinned service could silently miss on a real deployment."
        echo ""
    } >>"$TEST_REPORT_FILE"

    # The table-list oracle R-6 (phase 15) needs the OTHER endpoint of: what
    # did this migration ADD relative to FROM? Captured here (the after-stack
    # is fully migrated and running) rather than in phase 09, so it lives
    # beside the backup/restore artifacts it exists to support.
    local pg="opentranscribe-postgres"
    dbs_table_list "$pg" postgres opentranscribe >"$TEST_ROOT/snapshots/after/tables.txt"
    # ROLLBACK_INJECT_FAULT=stale-oracle (phase 15) compares the restore
    # against THIS directory on purpose, to prove the harness's own oracle
    # can be wrong. That self-check is only real if the directory exists —
    # measured: it didn't, so every digest read from it fell back to "?" and
    # mismatched everything, making the fault "work" for the wrong reason
    # (a missing file) rather than by actually exercising the diff logic.
    dbs_fingerprint "$pg" postgres opentranscribe "$TEST_ROOT/snapshots/after/db-fingerprint"
    # Record the POST-UPGRADE state restricted to the FROM release's columns. F-4 (phase
    # 17) needs this as its oracle: the recovery loop ends where the FIRST upgrade ended,
    # not where the deployment started, so comparing the recovered rows against the
    # PRE-upgrade snapshot fails on any migration that legitimately rewrites a FROM-era
    # column. Measured 2026-09-07 on the v0.3.3 hop: media_file.status is "COMPLETED" at
    # v0.3.3 and "completed" at v0.5.0 — an intentional enum-case normalisation. The
    # v0.4.1 hop passed only because that migration predates v0.4.1.
    if [[ -s "$TEST_ROOT/snapshots/before/db-fingerprint/media_file.columns" ]]; then
        dbs_digest_baseline_columns "$pg" postgres opentranscribe media_file \
            "$TEST_ROOT/snapshots/before/db-fingerprint/media_file.columns" \
            >"$TEST_ROOT/snapshots/after/media_file.from-cols.digest" 2>/dev/null ||
            rm -f "$TEST_ROOT/snapshots/after/media_file.from-cols.digest"
    fi

    # Verify the TO-side backup too — needed as phase 17's restore point and
    # it proves `backup` works on the MIGRATED schema, not just the
    # pre-migration one phase 06b already checked.
    local backups_dir="$TEST_ROOT/backups"
    local to_dump="$backups_dir/post-upgrade-${LOCAL_IMAGE_TAG}.sql"
    if ! dbs_dump "$pg" postgres opentranscribe "$to_dump"; then
        gr_die "could not take the post-upgrade (TO-side) backup"
    fi
    local restored_rows
    if restored_rows=$(dbs_verify_dump_restores "$pg" postgres "$to_dump" opentranscribe_verify_post); then
        as_assert_ge "post-upgrade backup restores cleanly into a scratch database" "${restored_rows:-0}" 1
    else
        as_record FAIL "post-upgrade backup restores cleanly into a scratch database" "replay failed — see log"
    fi
    dbs_scratch_drop "$pg" postgres opentranscribe_verify_post

    gr_ok "rollback tree staged at $stage_rollback; TO-side backup verified"
}

phase_14_damage_database() {
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD"

    if [[ "${ROLLBACK_INJECT_FAULT:-}" == "no-damage" ]]; then
        gr_warn "ROLLBACK_INJECT_FAULT=no-damage — damage step intentionally skipped (self-check)"
    else
        # Delete one of phase 05's seeded files — a user losing data, the
        # scenario a rollback exists for. Through the real API, not a raw SQL
        # poke: a poke tests postgres, not OpenTranscribe.
        local deleted_fid
        deleted_fid="$(head -1 "$TEST_ROOT/seeded-file-ids.txt")"
        echo "$deleted_fid" >"$TEST_ROOT/damage-deleted-file-id.txt"
        ac_curl -X DELETE "$API_BASE/files/$deleted_fid" >/dev/null ||
            gr_die "could not delete seeded file $deleted_fid to simulate damage"

        # Rename a speaker — a second, independent mutation shape (UPDATE, not
        # DELETE).
        local speaker_json speaker_uuid old_name new_name
        speaker_json="$(ac_curl "$API_BASE/speakers" 2>/dev/null || echo '{}')"
        speaker_uuid="$(echo "$speaker_json" | python3 -c '
import sys, json
d = json.load(sys.stdin)
items = d.get("speakers") if isinstance(d, dict) else d
items = items if isinstance(items, list) else []
print(items[0]["uuid"] if items else "")
' 2>/dev/null || echo "")"
        if [[ -n "$speaker_uuid" ]]; then
            old_name="$(echo "$speaker_json" | python3 -c '
import sys, json
d = json.load(sys.stdin)
items = d.get("speakers") if isinstance(d, dict) else d
items = items if isinstance(items, list) else []
print(items[0].get("name", "") if items else "")
' 2>/dev/null || echo "")"
            new_name="rollback-damage-rename-$(date +%s)"
            if ac_curl -X PATCH "$API_BASE/speakers/$speaker_uuid" \
                -H "Content-Type: application/json" \
                -d "{\"name\":\"$new_name\"}" >/dev/null 2>&1; then
                printf '%s\n%s\n%s\n' "$speaker_uuid" "$old_name" "$new_name" >"$TEST_ROOT/damage-speaker.txt"
            else
                gr_warn "could not rename speaker $speaker_uuid to simulate damage — R-4 will SKIP"
            fi
        else
            gr_warn "no speaker found to rename for damage simulation — R-4 will SKIP"
        fi
        # The phase-11 post-upgrade upload is left in place deliberately — it
        # is POST-backup data and phase 15's R-5 asserts it is ABSENT after
        # restoring to the pre-upgrade backup.
    fi

    local pg="opentranscribe-postgres"
    dbs_fingerprint "$pg" postgres opentranscribe "$TEST_ROOT/snapshots/damaged/db-fingerprint"

    # The damage must be real before the restore assertion means anything —
    # otherwise R-2 could pass by never having anything to fix.
    #
    # `before` was fingerprinted pre-upgrade (FROM schema) and `damaged` is
    # fingerprinted here post-upgrade (TO schema, 15 more media_file columns
    # by v0.5.0) — a bare whole-row digest comparison across that boundary
    # always differs regardless of whether phase 14 actually damaged
    # anything, the same schema-vs-damage conflation F-4 has (see its
    # comment in phase 18). Restrict both sides to before's column set so a
    # PASS here means the DAMAGE SIMULATION really changed a value, not that
    # the schema moved out from under an unrestricted comparison.
    local before_cols="$TEST_ROOT/snapshots/before/db-fingerprint/media_file.columns"
    local before_digest damaged_digest_restricted
    before_digest="$(cat "$TEST_ROOT/snapshots/before/db-fingerprint/media_file.digest" 2>/dev/null || echo '?')"
    if [[ -s "$before_cols" ]] &&
        damaged_digest_restricted="$(dbs_digest_baseline_columns "$pg" postgres opentranscribe media_file "$before_cols")"; then
        as_assert_ne "damage precondition: media_file digest changed by phase 14" \
            "$before_digest" "$damaged_digest_restricted"
    else
        as_record SKIP "damage precondition: media_file digest changed by phase 14" \
            "before-schema column list unavailable or no longer a subset of the current schema — cannot compute a schema-comparable digest"
    fi
}

phase_15_restore_and_assert() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    local pg="opentranscribe-postgres"
    local shipped_dump="$TEST_ROOT/backups/pre-upgrade-${FROM_VERSION}.sql"
    [[ -s "$shipped_dump" ]] || gr_die "pre-upgrade backup missing: $shipped_dump (phase 06b did not complete)"

    # Fault injection: corrupt the oracle the restore is about to load, so the
    # tail's own failure detection is exercised for real (issue #598 §9.3).
    #
    # MEASURED, not assumed (selftest-rollback-fault-injection.sh case 2): psql
    # reading a plain-format dump from a FILE treats an unterminated
    # `COPY ... FROM stdin` at EOF as simply ending the copy — no error, exit
    # 0 — rather than the parse failure a first guess would expect. A dump
    # truncated after the last statement it happens to complete therefore
    # still replays "cleanly" and silently drops whatever rows came after the
    # cut: the SAME failure shape issue #598 originally measured in
    # `restore_database` (reports success, changed nothing), reproduced structurally.
    # So the cut targets media_file's own COPY block specifically — its
    # header plus exactly one data row — so R-2/R-8 below are the assertions
    # expected to catch it, never R-1's exit code.
    local restore_source="$shipped_dump"
    if [[ "${ROLLBACK_INJECT_FAULT:-}" == "truncate" ]]; then
        restore_source="$TEST_ROOT/backups/pre-upgrade-${FROM_VERSION}.truncated.sql"
        local copy_line
        # `|| true` + in-shell trim, not `| head -1`: on NO match `grep` exits 1, pipefail
        # makes the pipeline 1, and this assignment aborts the script one line before the
        # `gr_die` written to explain exactly that case — replacing a named cause with a
        # bare exit. (`head -1` is also an early-exiting reader; both go at once.)
        copy_line="$(grep -n '^COPY public\.media_file ' "$shipped_dump" | cut -d: -f1 || true)"
        copy_line="${copy_line%%$'\n'*}"
        [[ -n "$copy_line" ]] || gr_die "ROLLBACK_INJECT_FAULT=truncate: could not find media_file's COPY line in $shipped_dump"
        head -n "$((copy_line + 1))" "$shipped_dump" >"$restore_source"
        gr_warn "ROLLBACK_INJECT_FAULT=truncate — restoring a dump cut mid-way through media_file's COPY block; R-1 is expected to still report success (0), R-2/R-8 below are EXPECTED to FAIL"
    fi

    local minio_pre="$TEST_ROOT/snapshots/damaged/minio_etags.json"
    _capture_minio_etags "$minio_pre"

    # Guardrail: the first genuinely destructive statement in the rollback
    # tail is the DROP DATABASE inside restore_database (scripts/lib/common.sh,
    # invoked here through opentranscribe.sh — the shipped front end, issue #613).
    # All four conditions of gr_assert_target_is_test_database must hold or it dies.
    gr_assert_target_is_test_database "$pg" opentranscribe "$TEST_ROOT/after/.env"

    local manager_stage
    manager_stage="$(_stage_manager_at "$TEST_ROOT/after")"
    gr_assert_not_repo_cwd "$manager_stage"

    pushd "$manager_stage" >/dev/null
    local restore_rc=0
    ./opentranscribe.sh restore --yes "$restore_source" || restore_rc=$?
    popd >/dev/null

    # R-1 is asserted the SAME way regardless of ROLLBACK_INJECT_FAULT=truncate:
    # per the measured note above, a mid-COPY truncation genuinely reports exit
    # 0 too. The corruption is caught below, by content (R-2/R-8), not here.
    as_assert_eq "R-1: restore command exits 0 on success" "0" "$restore_rc"

    # R-13 (issue #610): the restore must leave the application in whatever state
    # pg_restore_restart_decision itself would choose — restart on a head MATCH,
    # hold on a head MISMATCH — never a hardcoded "always stopped". A TO release that
    # ships zero new migrations (this exact v0.5.0 -> v0.5.1 hop: R-6 above already
    # found no post-FROM tables) restores a backup whose alembic head is IDENTICAL to
    # the running image's, which is the function's documented "same" -> restart branch,
    # not a schema mismatch. Asserting "always stopped" here was never actually testing
    # #610's regression (a running backend silently re-migrating a genuinely OLDER
    # schema forward) — it was asserting a fact that only holds when FROM and TO heads
    # differ, and no prior rehearsal had hit a same-head hop to notice.
    local restore_from_worktree="$TEST_ROOT/worktree-${FROM_VERSION}"
    local restore_from_head restore_to_head restore_expect_running
    restore_from_head="$(ver_alembic_head "$restore_from_worktree/backend" 2>/dev/null)" || restore_from_head=""
    restore_to_head="$(ver_alembic_head 2>/dev/null)" || restore_to_head=""
    if [[ -n "$restore_from_head" && -n "$restore_to_head" && "$restore_from_head" == "$restore_to_head" ]]; then
        restore_expect_running="opentranscribe-backend"
    else
        restore_expect_running=""
    fi
    # Captured whole, then trimmed to the first line. The filter is anchored, so `head -1`
    # was already a no-op — but under `set -euo pipefail` it is a no-op that can abort the
    # script on SIGPIPE, and R-13 is the direct regression assertion for #610.
    local backend_running
    backend_running="$(docker ps --format '{{.Names}}' --filter 'name=^opentranscribe-backend$')"
    backend_running="${backend_running%%$'\n'*}"
    as_assert_eq "R-13: restore left the application in the state pg_restore_restart_decision should have chosen" \
        "$restore_expect_running" "${backend_running:-}"

    as_record SKIP "R-12: no live writer at the moment of the drop" \
        "enforced inside scripts/lib/common.sh's restore_database via DROP DATABASE ... WITH (FORCE) and its own client-stop sequence (#599) — not independently observable from outside that function without instrumenting it"

    dbs_fingerprint "$pg" postgres opentranscribe "$TEST_ROOT/snapshots/restored/db-fingerprint"
    # F-4 (phase 17) compares the recovered row set against THIS one.
    # ⚠️ NOT snapshot_state: that also queries the API (files.json, routes.txt,
    # version.json), and R-13 above has just asserted the restore leaves the application
    # STOPPED on purpose — so those calls would all fail here. Only the DB half is
    # meaningful at this point, written with the same query snapshot_state uses.
    # ⚠️ And it must be WRITTEN: without it F-4 would compare against a file that does not
    # exist and pass over an empty set — the exact way R-6 passed for its entire life.
    mkdir -p "$TEST_ROOT/snapshots/restored"
    docker exec "$pg" psql -U postgres -d opentranscribe -tAc \
        "SELECT id, filename, status FROM media_file ORDER BY id" \
        >"$TEST_ROOT/snapshots/restored/media_files.txt" 2>/dev/null ||
        : >"$TEST_ROOT/snapshots/restored/media_files.txt"
    # R-6 below reads this. It was NEVER written: `snapshots/restored/tables.txt` had
    # exactly one reference in the whole tree — the `sort` that consumed it. `sort` on a
    # missing file prints nothing, so `comm -12` saw an empty set, `leaked` was always
    # empty, and R-6 PASSED UNCONDITIONALLY from the day it was written.
    dbs_table_list "$pg" postgres opentranscribe >"$TEST_ROOT/snapshots/restored/tables.txt"
    local fp_dir="$TEST_ROOT/snapshots/before/db-fingerprint"
    if [[ "${ROLLBACK_INJECT_FAULT:-}" == "stale-oracle" ]]; then
        fp_dir="$TEST_ROOT/snapshots/after/db-fingerprint"
        gr_warn "ROLLBACK_INJECT_FAULT=stale-oracle — comparing against the AFTER (post-upgrade) fingerprint on purpose; digest assertions below are EXPECTED to FAIL"
    fi
    # R-2 (media_file), R-7 (alembic_version, cross-checked again below), R-9
    # (transcript_segment), R-10 (user) — one content-digest diff per table.
    # dbs_diff_fingerprints already records PASS/FAIL per table via as_record
    # (see its own doc comment); its non-zero return is informational, NOT
    # meant to be fatal. Called bare under `set -euo pipefail` (line 55) a
    # single mismatch would kill the whole script on the spot, silently
    # truncating phases 16-18 (issue #617) — guard it like
    # selftest-rollback-fault-injection.sh already does.
    if dbs_diff_fingerprints "$fp_dir" "$TEST_ROOT/snapshots/restored/db-fingerprint" "restore"; then
        gr_log "restore: all table content digests match the pre-restore snapshot"
    else
        gr_warn "restore: at least one table content digest differs from the pre-restore snapshot — recorded as FAIL above, continuing"
    fi

    # R-6: no table introduced by a post-FROM migration survives the restore —
    # derived from the table-list snapshots (after MINUS before), never a
    # hardcoded name.
    # `leaked=""`, not a bare `local leaked`: the SKIP branch below (no new tables to
    # check) never assigns it, and the later `[[ -n "$leaked" ]]` read under
    # `set -euo pipefail` treats a merely-declared-but-unassigned local as unbound —
    # exactly the #617/#618 family this file otherwise guards against, just via `set -u`
    # instead of a pipeline. Reproduced live: v0.5.0 -> v0.5.1 adds no tables, R-6 SKIPs,
    # and the script died here instead of reaching phases 16-18.
    local new_tables leaked="" snap missing_snaps=()
    for snap in before after restored; do
        [[ -s "$TEST_ROOT/snapshots/$snap/tables.txt" ]] || missing_snaps+=("$snap")
    done
    if ((${#missing_snaps[@]} > 0)); then
        # An absent snapshot is a REFUSAL, not an empty set. Reading one with `sort` and
        # letting the empty result flow into `comm` is precisely what made this assertion
        # unfailable — and it fails OPEN, claiming nothing leaked while checking nothing.
        as_record FAIL "R-6: no post-FROM-migration table survives the restore" \
            "table-list snapshot(s) missing or empty: ${missing_snaps[*]} — R-6 verified NOTHING"
    else
        new_tables="$(comm -23 <(sort "$TEST_ROOT/snapshots/after/tables.txt") <(sort "$TEST_ROOT/snapshots/before/tables.txt"))"
        if [[ -z "$new_tables" ]]; then
            # Non-vacuity: with no new tables there is nothing for R-6 to detect, so a PASS
            # would be free. Say so instead of banking it as evidence.
            as_record SKIP "R-6: no post-FROM-migration table survives the restore" \
                "the ${FROM_VERSION:-FROM} -> ${TO_VERSION:-TO} upgrade adds no tables, so this check has nothing to detect"
        else
            leaked="$(comm -12 <(echo "$new_tables") <(sort "$TEST_ROOT/snapshots/restored/tables.txt"))"
            as_assert "R-6: no post-FROM-migration table survives the restore" '[[ -z "$leaked" ]]'
        fi
    fi
    # `if`, not `[[ ... ]] && cmd`. MEASURED 2026-09-07: mid-function that list does
    # NOT trip `set -e` (bash exempts it), so this is defensive rather than a fix —
    # it only becomes an abort if the line ever ends up last in a function. Stated
    # explicitly because the opposite was assumed here once and was wrong.
    if [[ -n "$leaked" ]]; then
        gr_warn "post-FROM tables that survived the restore: $leaked"
    fi

    # R-7: alembic_version restored to the FROM release's OWN head, derived
    # from that release's migration chain in the phase-03 worktree — the same
    # measured-vs-derived pair phase 10 already uses, replayed here after a
    # restore instead of after a forward migration.
    local restored_head derived_from_head
    # ⚠️ `|| restored_head=""`, never a bare assignment. Under `set -euo pipefail` a
    # command-substitution assignment whose pipeline fails ABORTS the script, and with
    # `2>/dev/null` it does so printing NOTHING — the phase simply stops and the EXIT
    # traps run. That is the ABORT half of the #617/#618 family, and it is what silently
    # truncated phases 16-18 of the v0.3.3 hop after R-6 passed (2026-09-07): no error,
    # no FAIL line, just a missing rest-of-phase. An unreadable probe must become an
    # EMPTY value the assertion below can report, not a dead script.
    local restored_head_err=""
    restored_head="$(docker exec "$pg" psql -tA -U postgres opentranscribe \
        -c "SELECT version_num FROM alembic_version;" 2>"$TEST_ROOT/.restored-head.err" | tr -d '[:space:]')" ||
        restored_head=""
    # Keep the reason. Discarding stderr here is what made the first investigation of this
    # failure produce `actual=''` and nothing else — an empty value that could mean the
    # container was gone, the database was mid-recreate, or the table did not exist yet.
    [[ -s "$TEST_ROOT/.restored-head.err" ]] && restored_head_err="$(head -c 200 "$TEST_ROOT/.restored-head.err" | tr '\n' ' ')"
    local from_worktree="$TEST_ROOT/worktree-${FROM_VERSION}"
    if derived_from_head="$(ver_alembic_head "$from_worktree/backend" 2>/dev/null)"; then
        if grep -q "pre-Alembic schema" "$TEST_ROOT/snapshots/before/alembic_head.txt" 2>/dev/null; then
            # ⚠️ Check whether the premise APPLIES before asserting it. FROM releases below
            # the Alembic cutover never created alembic_version at all — phase 06b already
            # recorded that as "(alembic_version table absent — pre-Alembic schema)". R-7
            # derived an expected head from the FROM worktree's migration chain and demanded
            # the DB match it, so on the v0.3.3 hop it reported a restore failure for a table
            # that release never wrote. The backup and the restore were both correct.
            # The same guard already exists at the phase-10 equivalent of this check.
            as_record SKIP "R-7: alembic_version restored to the FROM release's own head" \
                "${FROM_VERSION} predates Alembic in this project (no alembic_version table exists to restore); the derived head '${derived_from_head}' describes the migration chain, not anything that release ever wrote to the DB"
        elif [[ -z "$restored_head" ]]; then
            as_record FAIL "R-7: alembic_version restored to the FROM release's own head" \
                "could not read alembic_version after the restore (expected '${derived_from_head}'). psql said: ${restored_head_err:-<no stderr captured>}"
        else
            as_assert_eq "R-7: alembic_version restored to the FROM release's own head" "$derived_from_head" "$restored_head"
        fi
    else
        as_record SKIP "R-7: alembic head" "FROM worktree chain is not single-headed"
    fi

    # R-8: no duplicate rows — the append-instead-of-replace failure mode
    # (issue #598 §3) produces exactly this on a table without a PK conflict.
    local t label total distinct_ct
    for t in media_file transcript_segment speaker '"user"'; do
        label="${t//\"/}"
        # Same guard as restored_head above: these two already expect a possibly-empty
        # result (see `${total:-?}` below), but a bare assignment never reaches that —
        # it kills the phase first.
        total="$(docker exec "$pg" psql -tA -U postgres opentranscribe -c "SELECT count(*) FROM ${t};" 2>/dev/null | tr -d '[:space:]')" || total=""
        distinct_ct="$(docker exec "$pg" psql -tA -U postgres opentranscribe -c "SELECT count(DISTINCT id) FROM ${t};" 2>/dev/null | tr -d '[:space:]')" || distinct_ct=""
        as_assert_eq "R-8: no duplicate rows in ${label}" "${total:-?}" "${distinct_ct:-?}"
    done

    # R-11: the DB restore must not disturb MinIO — the honest scoping
    # statement that media is not part of what this mechanism restores.
    local minio_post="$TEST_ROOT/snapshots/restored/minio_etags.json"
    _capture_minio_etags "$minio_post"
    as_assert_diff_files "R-11: MinIO ETag list unchanged by the DB-only restore" "$minio_pre" "$minio_post"

    # R-3/R-4/R-5 moved to phase 16 (issue #610): they assert that restored data is
    # visible THROUGH THE APPLICATION, but per R-13 above, nothing is up here to serve
    # it any more — restore now leaves the app stopped on purpose. Serving a
    # FROM-schema database is the FROM image's job (this phase's subject is whatever
    # was running before the restore, i.e. TO), so the checks belong in phase 16,
    # after `update --rollback` has put the FROM image in front of it. Before this
    # fix they ran here and passed only because the STILL-RUNNING TO image
    # force-migrated the data into a shape it could read — i.e. they were green
    # BECAUSE of the bug.
}
