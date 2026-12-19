#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: phases 06b-09: the pre-upgrade backup, the swap to the new release, start and the post-upgrade snapshot.
# Defines functions only (plus the shared state the phases read); needs the caller's variables and libs.

# The caller runs under these options; restating them lets shellcheck see that errexit is on here.
set -euo pipefail

# ─── Phase 06b: the pre-upgrade backup — the rollback oracle (issue #598) ───
#
# Runs while the FROM stack is up and seeded, exactly where upgrading.md's
# step 1 tells a real user to take a backup before upgrading. Two artifacts,
# because two different audiences run two different procedures (#598 §2.2,
# amended by #613): an installed deployment copy-pastes the raw pg_dump recipe
# upgrading.md gives it as a fallback, and can ALSO use `./opentranscribe.sh
# backup` — the shipped wrapper around that same recipe, and (since #613) the
# only backup command a real production install actually has.
phase_06b_pre_upgrade_backup() {
    local pg
    pg="$(sc_container postgres)"
    local db_user="postgres"
    local db_name="opentranscribe"
    local backups_dir="$TEST_ROOT/backups"
    mkdir -p "$backups_dir"

    # issue #617: phase_05_seed_data's wait loop only waits for status=completed —
    # that flip is what FIRES postprocess.py's _dispatch_speaker_attributes, not
    # a signal that it has finished. Both backup artifacts below and the
    # dbs_fingerprint oracle at the end of this phase read the `speaker` table,
    # so wait for that fire-and-forget detection to settle on every seeded file
    # BEFORE taking any of them — otherwise the "before" snapshot can land
    # mid-write and produce a false digest mismatch in phase 15/17.
    if [[ -s "$TEST_ROOT/seeded-file-ids.txt" ]]; then
        local seeded_uuids=()
        while IFS= read -r f; do
            seeded_uuids+=("$f")
        done <"$TEST_ROOT/seeded-file-ids.txt"
        dbs_wait_for_speaker_attributes "$pg" "$db_user" "$db_name" 300 "${seeded_uuids[@]}" ||
            gr_warn "proceeding with the pre-upgrade backup even though speaker attribute detection had not settled — a digest mismatch below is now recorded, not fatal (Fix 1, issue #617)"
    else
        gr_warn "no $TEST_ROOT/seeded-file-ids.txt — skipping the speaker-attribute settle wait"
    fi

    # issue #619: the SAME class of race as the speaker-table one above, for two more
    # tables. media_file has several async post-completion writers of its own (not
    # individually tracked, unlike the speaker predicates above), and this is also the
    # window app/startup/maintenance.py's one-time embedding-normalization startup task (fires ~60s
    # after backend startup, touching system_settings) can land in — straddling THIS
    # phase's two backup snapshots below produced the intermittent "opentranscribe.sh
    # backup produces the same content as the shipped pg_dump recipe" failure. Waiting
    # for both tables' content digests to stop moving before taking either dump shrinks
    # the residual race window to "changed in between the wait finishing and the first
    # dump starting" rather than eliminating it outright — same best-effort posture as
    # the speaker-attribute wait above.
    dbs_wait_for_media_file_settled "$pg" "$db_user" "$db_name" 120 ||
        gr_warn "proceeding with the pre-upgrade backup even though media_file had not settled — a digest mismatch in phase 17's F-4 is now a known possibility, not fatal (issue #619)"
    dbs_wait_for_system_settings_settled "$pg" "$db_user" "$db_name" 90 ||
        gr_warn "proceeding with the pre-upgrade backup even though system_settings had not settled — the shipped-vs-wrapper backup content-diff assertion below may still race issue #619's window"

    # Guard the repo's OWN ./backups/ and .env for the rest of this run — both
    # opentranscribe.sh commands below and every later rollback-tail phase are staged
    # under TEST_ROOT, but the guard needs to be armed before the first one
    # runs, not after.
    gr_fingerprint_repo_backups

    # Artifact 1 — the SHIPPED procedure (upgrading.md step 1): a plain
    # `docker compose exec -T postgres pg_dump`, run from the staged before/
    # directory so compose resolves THIS run's project.
    local shipped_dump="$backups_dir/pre-upgrade-${FROM_VERSION}.sql"
    if ! dbs_dump "$pg" "$db_user" "$db_name" "$shipped_dump"; then
        gr_die "shipped pg_dump procedure failed — cannot take the rollback oracle backup"
    fi
    gr_ok "shipped-procedure backup: $shipped_dump"

    # Artifact 2 — ./opentranscribe.sh backup, exercised through a copy staged under
    # TEST_ROOT (never the repo checkout — see _stage_manager_at's doc comment).
    #
    # WHICH copy of the script is feature-detected, not assumed. A real user standing
    # here is on $FROM_VERSION and has FROM's script; if that release shipped a `backup`
    # arm this rehearses their actual command. If it did not — v0.4.1 did not, issue
    # #613 added it for v0.5.0 — then no such user could run this at all, artifact 1
    # above IS their documented procedure, and this artifact falls back to the TO
    # script so the wrapper-vs-recipe equivalence below still gets checked.
    local manager_src manager_stage
    manager_src="$(_manager_source_for backup)"
    if [[ "$manager_src" == "$REPO_ROOT" && -d "$TEST_ROOT/worktree-${FROM_VERSION}" ]]; then
        as_record SKIP "'./opentranscribe.sh backup' as a ${FROM_VERSION} user would run it" \
            "${FROM_VERSION}'s opentranscribe.sh has no backup arm, so no user of that release could run this command; upgrading.md's raw pg_dump recipe (artifact 1 above) is their documented path. Falling back to the ${TO_VERSION} script for the equivalence check below."
    fi
    manager_stage="$(_stage_manager_at "$TEST_ROOT/before" "$manager_src")"
    gr_assert_not_repo_cwd "$manager_stage"
    pushd "$manager_stage" >/dev/null
    ./opentranscribe.sh backup || {
        popd >/dev/null
        gr_die "'./opentranscribe.sh backup' failed"
    }
    popd >/dev/null
    # Captured whole, then trimmed to the first line — NOT `ls -t ... | head -1`. This script
    # runs under `set -euo pipefail`: `head -1` exits after the first line, so with more than
    # one dump present `ls` takes SIGPIPE (141), `pipefail` makes 141 the pipeline's status,
    # and the ASSIGNMENT then aborts the whole script with no error trace — the #617/#618
    # silent-truncation family, in the phase that is supposed to prove a backup restores.
    local manager_dump
    # `ls` exits non-zero when the glob matches nothing — a bare assignment turns "the
    # manager wrote no backup" into a silent phase abort instead of a reportable finding.
    manager_dump="$(ls -t "$manager_stage/backups"/opentranscribe_backup_*.sql 2>/dev/null)" || manager_dump=""
    manager_dump="${manager_dump%%$'\n'*}"
    [[ -n "$manager_dump" && -s "$manager_dump" ]] ||
        gr_die "'./opentranscribe.sh backup' produced no dump file"
    gr_ok "opentranscribe.sh-wrapper backup: $manager_dump"

    # The wrapper claims to be a wrapper — prove it. Diff modulo pg_dump's own
    # "-- Dumped at" / "-- Dumped by" timestamp comment lines, the only lines
    # that legitimately differ between two dumps taken seconds apart.
    if diff -q \
        <(grep -vE '^-- Dumped (at|by)' "$shipped_dump") \
        <(grep -vE '^-- Dumped (at|by)' "$manager_dump") >/dev/null 2>&1; then
        as_record PASS "opentranscribe.sh backup produces the same content as the shipped pg_dump recipe"
    else
        as_record FAIL "opentranscribe.sh backup produces the same content as the shipped pg_dump recipe" \
            "$(diff -u "$shipped_dump" "$manager_dump" | head -10 | tr '\n' ' ')"
    fi

    # The cheapest place to learn a backup does not restore: replay it into a
    # scratch database in the SAME container, never the database under test.
    local scratch_rows
    if scratch_rows=$(dbs_verify_dump_restores "$pg" "$db_user" "$shipped_dump" opentranscribe_verify_pre); then
        as_assert_ge "pre-upgrade backup restores cleanly into a scratch database" "${scratch_rows:-0}" 1
    else
        as_record FAIL "pre-upgrade backup restores cleanly into a scratch database" "replay failed — see log"
    fi
    dbs_scratch_drop "$pg" "$db_user" opentranscribe_verify_pre

    # The digest-level oracle phase 15's restore is measured against, and the
    # table-list oracle phase 15's R-6 (no post-FROM-migration table survives)
    # is derived from.
    dbs_fingerprint "$pg" "$db_user" "$db_name" "$TEST_ROOT/snapshots/before/db-fingerprint"
    dbs_table_list "$pg" "$db_user" "$db_name" >"$TEST_ROOT/snapshots/before/tables.txt"
}

# _replay_release_manifest SRC_TREE DST_DIR
#   Copy every artifact release-manifest.txt lists from SRC_TREE into DST_DIR — the
#   local-filesystem equivalent of what `./opentranscribe.sh update-full` downloads.
#
#   This replaces a hand-written `cp` list (base compose, prod compose, gpu overlay,
#   opentranscribe.sh). That list was a FOURTH place the set of deployment artifacts was
#   maintained, alongside the installer, update-full, and the release-validate workflow —
#   the exact duplication release-manifest.txt was created to end, and its header records
#   the two production bugs the earlier duplicates caused. Concretely, the old list left
#   the after-stack with no nginx overlay, no backup overlay and
#   none of scripts/, so `get_compose_files()` could not have selected them and
#   `fix_model_cache_permissions`' remedy hint pointed at a file that was not there.
#
#   `optional` entries are skipped when absent (a release may not carry them);
#   `preserve` entries are skipped outright, exactly as update-full skips them.
_replay_release_manifest() {
    local src="$1" dst="$2"
    local manifest="$src/release-manifest.txt"
    [[ -f "$manifest" ]] || gr_die "no release-manifest.txt in $src — cannot stage a deployment the way update-full would"

    local line path flags copied=0 skipped=0
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in '' | '#'*) continue ;; esac
        path="$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')"
        flags="$(printf '%s' "$line" | cut -s -f2)"
        [[ -n "$path" ]] || continue
        case ",$flags," in *,preserve,*) continue ;; esac

        if [[ ! -f "$src/$path" ]]; then
            case ",$flags," in
                *,optional,*)
                    skipped=$((skipped + 1)); continue
                    ;;
                *) gr_die "release-manifest.txt lists $path but $src does not have it" ;;
            esac
        fi
        mkdir -p "$dst/$(dirname "$path")"
        cp "$src/$path" "$dst/$path"
        case ",$flags," in *,exec,*) chmod +x "$dst/$path" ;; esac
        copied=$((copied + 1))
    done <"$manifest"
    gr_ok "staged $copied manifest artifacts into $dst ($skipped optional entries absent)"
}

phase_07_swap_to_new() {
    local stage_before="$TEST_ROOT/before"
    local stage_after="$TEST_ROOT/after"

    # IMPORTANT: keep the SAME named volumes so the upgrade is in-place against
    # the data the FROM stack populated. We do this by reusing the same
    # COMPOSE_PROJECT_NAME (default 'opentranscribe') across both stages.
    mkdir -p "$stage_after"

    # Stage the after-tree the way `./opentranscribe.sh update-full` builds one: from
    # release-manifest.txt, not from a list written here. This is also the step that
    # justifies phase 08 running the TO script — update-full is what puts it on a real
    # user's disk. See _replay_release_manifest above and REHEARSAL_ALIGNMENT_PLAN.md
    # finding C for why phase 08 cannot instead run FROM's script.
    _replay_release_manifest "$REPO_ROOT" "$stage_after"
    [[ -f "$stage_after/deploy/compose/docker-compose.prod.yml" ]] || gr_die "current head missing deploy/compose/docker-compose.prod.yml"

    # deploy/compose/docker-compose.prod.yml declares `build: context: ./docs-site` for the
    # docs service even though it normally just pulls a published image. With
    # pull_policy forced to 'never' below, an absent local docs image falls
    # back to that build context — a real user always has docs-site/ in their
    # checkout, but this staged "after" tree didn't, so the docs container's
    # own upgrade was silently skipped ("unable to prepare context") instead
    # of actually being exercised.
    # Build artifacts excluded — see cp_stage_docs_context in lib/compose-patch.sh. The bare
    # `cp -r` this replaces copied 1.1 GB / 40,164 files (918 MB of it node_modules) per
    # staging, twice a hop, two hops a rehearsal.
    cp_stage_docs_context "$REPO_ROOT/docs-site" "$stage_after/docs-site"

    cp_inject_labels_all "$stage_after" "$TEST_LABEL"
    sc_apply_namespace "$stage_after"
    cp_force_pull_policy "$stage_after/deploy/compose/docker-compose.prod.yml" never

    # NO per-service cp_pin_image_tag here, deliberately.
    #
    # Those pins wrote `:$LOCAL_IMAGE_TAG` literally into backend/frontend/9 celery
    # services, which meant phase 08's `update --version` was not what actually moved
    # them — the harness had already done it. The upgrade this scenario exists to prove
    # was therefore only ever measured on the four services OUTSIDE that hardcoded list.
    # Every service in deploy/compose/docker-compose.prod.yml resolves ${OT_IMAGE_TAG:-latest}
    # (test_every_prod_service_image_is_tag_pinnable guards that statically), so leaving
    # them alone makes the .env rewrite performed by the real command the SOLE mechanism
    # — and phase 10/12's version and tag assertions the thing that catches it if it did
    # not happen. Phase 13 already re-stages without these pins for the same reason.

    # Note: deploy/compose/docker-compose.gpu.yml is now staged by _replay_release_manifest above,
    # unconditionally — that is what a real deployment has on disk. Whether it is
    # SELECTED is get_compose_files()' decision, driven by FORCE_CPU_MODE in the .env
    # phase 03 generated (see its TEST_USE_GPU block). The harness no longer decides by
    # withholding the file.

    # Reuse the SAME .env so credentials and ports are preserved across the
    # upgrade (mirrors what a real user sees on disk).
    cp "$stage_before/.env" "$stage_after/.env"

    # OT_IMAGE_TAG is deliberately left at FROM_VERSION here — every service image
    # resolves ${OT_IMAGE_TAG:-latest}, so nothing upgrades until it moves. That move
    # used to happen here via a hand-rolled `sed`, which is also what `opentranscribe.sh
    # update --version` does to a real user's .env — except the sed never recorded
    # `# OT_PREVIOUS_IMAGE_TAG`, so a `--rollback` invoked at the end of this scenario
    # had no target and exited 1 (issue #598 §2.4). Phase 08 runs the real
    # `update --version` command instead, which performs the same rewrite AND writes the
    # rollback bookkeeping phase 12 checks and phase 16 depends on.
    gr_ok "after-stack .env left at OT_IMAGE_TAG=${FROM_VERSION} — phase 08's real 'update --version' does the rewrite"
}

# The report is opened by phase 08 (the first phase with assertions of its own) and
# appended to by phase 10 and the rollback tail. Idempotent within a process so two
# callers cannot stack two headers on one file, and so a resumed run that skips phase 08
# still gets a header from phase 10.
REPORT_INITIALISED=0
_init_report() {
    TEST_REPORT_FILE="$TEST_ROOT/REPORT.md"
    export TEST_REPORT_FILE
    ((REPORT_INITIALISED == 0)) || return 0
    REPORT_INITIALISED=1
    # A resumed run must not erase the verdicts already recorded: the report is the only place a
    # FAIL from an earlier process is still written down. Only --force starts a new report.
    if [[ -s "$TEST_REPORT_FILE" ]] && ((DO_FORCE == 0)); then
        return 0
    fi
    : >"$TEST_REPORT_FILE"
    {
        echo "# Release Test Report — Scenario B (upgrade $FROM_VERSION → $LOCAL_IMAGE_TAG)"
        echo ""
        echo "- Project:    $TEST_PROJECT_NAME"
        echo "- Test root:  $TEST_ROOT"
        echo "- From:       $FROM_VERSION (Docker Hub)"
        echo "- To:         $LOCAL_IMAGE_TAG (local build)"
        echo "- Started:    $(date -Iseconds)"
        echo ""
        echo "## Migration log excerpt"
        echo '```'
        cat "$TEST_ROOT/migration-log.txt" 2>/dev/null || echo "(none captured)"
        echo '```'
        echo ""
        echo "## Assertions"
        echo ""
        echo "| Status | Assertion | Detail |"
        echo "|---|---|---|"
    } >>"$TEST_REPORT_FILE"
}

phase_08_start_new() {
    local stage_after="$TEST_ROOT/after"

    # Clear any stale daemon network state BEFORE invoking 'update' so that
    # the user-facing upgrade command runs against a clean host — same as a
    # real user's environment would be.
    _clean_stale_opentranscribe_network

    # Invoke the actual './opentranscribe.sh update --version' command. This
    # is what real users run to upgrade to a specific release. It does
    # 'compose down && compose pull && compose up -d' under the hood (plus the
    # .env rewrite and rollback bookkeeping --version adds), but going through
    # the script means we validate the code path users actually exercise —
    # not a hand-rolled sequence that could silently drift from the real
    # behavior. `--version` (over a bare `update`) is what actually moves
    # OT_IMAGE_TAG to LOCAL_IMAGE_TAG now that phase 07 no longer seds it, and
    # it is also the only path that records `# OT_PREVIOUS_IMAGE_TAG`, which
    # phase 12 asserts and phase 16's `--rollback` depends on (issue #598).
    #
    # WHY THE **TO** SCRIPT DRIVES THIS, when phase 04 deliberately used FROM's.
    # Measured against the real FROM release (v0.4.1): its `update` has no `--version`
    # at all — it can only pull whatever `:latest` currently is, and the version under
    # test is unreleased and not on Docker Hub, so FROM's script CANNOT reach it. There
    # is no "run the upgrade from the old script" variant to test here. What puts the TO
    # script on a real user's disk is `update-full`, which re-downloads every artifact in
    # release-manifest.txt — which is precisely what phase 07 now replays.
    # REHEARSAL_ALIGNMENT_PLAN.md finding C has the full table.
    #
    # `./opentr.sh` is again deliberately absent: dev-only, not in release-manifest.txt,
    # and no curl install has it (see _stage_manager_at).
    pushd "$stage_after" >/dev/null
    gr_log "running './opentranscribe.sh update --version ${LOCAL_IMAGE_TAG}' (real user upgrade path)"
    ./opentranscribe.sh update --version "$LOCAL_IMAGE_TAG" ||
        gr_die "opentranscribe.sh update --version failed"
    popd >/dev/null

    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    # Migrations may take several minutes on a populated DB — the healthcheck
    # start_period in docker-compose.yml is 600s and we mirror that budget.
    ac_wait_for_health 900

    # The migrate one-shot's log, as the manager saved it before removing the container.
    uc_capture_migration_log "$stage_after" "$TEST_ROOT/migration-log.txt" || true

    # The report is opened HERE now, not in phase 10, because this phase has assertions
    # of its own and as_record would otherwise write rows into a file phase 10 then
    # truncates. _init_report is idempotent per process, so phase 10 still gets its
    # header on a resumed run where this phase was skipped. The migration-log excerpt it
    # embeds is captured just above, which is why the call sits here and not earlier.
    _init_report
    uc_assert_oneshot_tidy "$stage_after"

    # What did the TO release's selector choose for the upgraded stack? Asserted so that
    # "the upgrade exited 0" is no longer the whole verdict — a `get_compose_files()`
    # regression that dropped the GPU overlay would otherwise show up only as unexplained slowness weeks later.
    cc_assert_chain "after upgrade to ${LOCAL_IMAGE_TAG}" "$stage_after" "$REPO_ROOT"
}

phase_09_snapshot_post() {
    snapshot_state after
}
