#!/bin/bash
# Sourced by test-upgrade.sh: how Scenario B runs the SHIPPED update commands. The host-network
# precondition every `opentranscribe.sh update` call needs, and the rollback branch: which
# `update --rollback` outcome the documented product behaviour predicts for this hop.
#
# ROLLBACK BRANCH (owner decision 2026-12-10). `update --version` / `--rollback` are images-only:
# they keep the TO compose files and move OT_IMAGE_TAG. Across a release that adds an app image
# (v0.7.0 adds davidamacey/opentranscribe-engine; v0.6.x never published one) that cannot work,
# and the product refuses BEFORE stopping anything (missing image, or a data service the older
# release cannot open). The documented way back is a fresh install of the older release with
# both backups restored (docs-site/docs/operations/upgrading-to-0-7-0.md, "Rolling back to
# 0.6.x"). So for such a hop, phase 14b asserts that refusal against the RUNNING TO stack, and
# phase 16 (the FROM image serving the restored database) is not applicable. A same-topology hop
# keeps the full phase 15-16 rollback.
#
# Also what a healthy update leaves behind: the one-shot tidy-up (uc_*).
#
# Needs REPO_ROOT, FROM_VERSION, LOCAL_IMAGE_TAG, TEST_ROOT, TEST_BACKEND_PORT,
# TEST_FRONTEND_PORT, TEST_ADMIN_EMAIL/PASSWORD, GR_SCENARIO_PROJECT and the gr_/ac_/as_ libraries.

# uc_capture_migration_log INSTALL_DIR OUT
#   The upgrade's migrate output for the report. Once the stack is healthy the manager saves a
#   finished one-shot's log to INSTALL_DIR/logs/migrate.log and removes its container
#   (common.sh's ot_remove_finished_oneshots), so the container is no source any more; nor is the
#   backend, which never migrates (the one-shot does). Returns 1 when the manager saved nothing.
uc_capture_migration_log() {
    local saved="$1/logs/migrate.log"
    [[ -s "$saved" ]] || return 1
    tail -n 40 "$saved" >"$2"
}

# uc_assert_oneshot_tidy INSTALL_DIR
#   Records whether the update left the one-shot tidy-up's two effects: migrate's log saved and its
#   finished container gone from this scenario's compose project. Call after _init_report.
uc_assert_oneshot_tidy() {
    local saved="$1/logs/migrate.log" left
    as_assert_file "update saved the migrate one-shot's log" "$saved"
    if left=$(docker ps -aq --filter "label=com.docker.compose.project=${GR_SCENARIO_PROJECT:?}" \
        --filter label=com.docker.compose.service=migrate); then
        as_assert_eq "update removed the finished migrate container" "" "$left"
    else
        as_record FAIL "update removed the finished migrate container" "docker ps failed"
    fi
}

# Defensive cleanup for the stale-network-endpoint daemon bug. If a previous
# unclean shutdown (backend SIGKILL'd by a too-short healthcheck, crashed
# docker engine, etc.) left the 'opentranscribe_default' bridge in a state
# where the endpoint DB disagrees with the container list, 'compose down'
# fails with "has active endpoints" and a daemon restart becomes the only
# escape. Real users cannot restart dockerd, so we must prevent the bug from
# reaching phase 08 at all — detect empty-but-stuck networks up front and
# clear them before invoking the upgrade command.
_clean_stale_opentranscribe_network() {
    local net=opentranscribe_default
    docker network inspect "$net" >/dev/null 2>&1 || return 0
    local attached
    attached=$(docker network inspect "$net" --format '{{len .Containers}}' 2>/dev/null || echo 0)
    if [[ "$attached" != "0" ]]; then
        return 0 # network is in use — not stale
    fi
    gr_log "removing stale empty '$net' network before upgrade"
    if docker network rm "$net" >/dev/null 2>&1; then
        gr_ok "stale network cleared"
        return 0
    fi
    # "has active endpoints" on an empty network means the daemon's endpoint
    # DB is out of sync. Try to force-disconnect any phantom endpoints via
    # the raw API and retry. This is the non-destructive workaround that
    # avoids a 'systemctl restart docker'.
    gr_warn "network rm refused; attempting endpoint force-disconnect"
    local phantom_ids
    phantom_ids=$(docker network inspect "$net" --format '{{range $k,$v := .Containers}}{{$k}} {{end}}' 2>/dev/null)
    for cid in $phantom_ids; do
        docker network disconnect -f "$net" "$cid" >/dev/null 2>&1 || true
    done
    docker network rm "$net" >/dev/null 2>&1 ||
        gr_warn "could not remove stale network — upgrade may fail; run 'docker network prune'"
}

# rb_repos_the_to_adds FROM_TAG
#   The app image repositories (davidamacey/opentranscribe-*) the TO's base + prod compose files
#   name and FROM_TAG's never did, one per line. Empty = same topology. Returns 2 when FROM_TAG's
#   compose file cannot be read: an unreadable FROM would otherwise read as "everything is new".
rb_repos_the_to_adds() {
    local from to
    from="$(git -C "$REPO_ROOT" show "$1:docker-compose.yml" 2>/dev/null)" || return 2
    # FROM_TAG keeps its prod overlay at the root (before 0.7.0) or under deploy/compose/ (since).
    from+=$'\n'"$(git -C "$REPO_ROOT" show "$1:deploy/compose/docker-compose.prod.yml" 2>/dev/null ||
        git -C "$REPO_ROOT" show "$1:docker-compose.prod.yml" 2>/dev/null || true)" # move-map: keep
    to="$(cat "$REPO_ROOT/docker-compose.yml" "$REPO_ROOT/deploy/compose/docker-compose.prod.yml" 2>/dev/null)" || return 2
    comm -13 <(grep -oE 'davidamacey/opentranscribe-[a-z0-9-]+' <<<"$from" | sort -u) \
        <(grep -oE 'davidamacey/opentranscribe-[a-z0-9-]+' <<<"$to" | sort -u)
}

# rb_cross_topology_tail_not_applicable
#   For a cross-topology hop, record phase 16's restored-data checks as not applicable and return
#   0 (the caller returns); for a same-topology hop return 1 (the caller runs the full rollback).
rb_cross_topology_tail_not_applicable() {
    local added
    added="$(rb_repos_the_to_adds "$FROM_VERSION")" || gr_die "cannot read ${FROM_VERSION}'s compose files to choose the rollback branch"
    [[ -n "$added" ]] || return 1
    local why="cross-topology hop: ${FROM_VERSION} publishes no ${added//$'\n'/, }, so no FROM image can serve the restored database (phase 14b asserted the documented refusal; phase 15's digests and F-4 cover the restored rows)"
    as_record NA "R-3: file deleted in phase 14 is back, addressable via the API" "$why"
    as_record NA "R-4: renamed speaker has its pre-damage name" "$why"
    as_record NA "R-5: post-backup upload (phase 11) is ABSENT after restore" "$why"
    return 0
}

# The stack's containers as `id name image state` lines (every state, so a stopped one counts).
rb_stack_snapshot() {
    docker ps -a --filter "label=com.docker.compose.project=${GR_SCENARIO_PROJECT:?}" \
        --format '{{.ID}} {{.Names}} {{.Image}} {{.State}}' 2>/dev/null | sort
}

# The media_file rows the API serves from, as `id|filename|status` (lib/offline-db-read.sh reads
# the same rows with the stack gone).
RB_MEDIA_ROWS_SQL="SELECT id, filename, status FROM media_file ORDER BY id;"
rb_media_rows() {
    docker exec "$(sc_container postgres)" psql -tA -F'|' -U postgres opentranscribe \
        -c "$RB_MEDIA_ROWS_SQL" 2>/dev/null || true
}

# rb_api_state -> `version|files` as the running backend reports them (login included).
rb_api_state() {
    local version files=-1
    version="$(curl -fsS --max-time 10 "$API_BASE/version" 2>/dev/null |
        python3 -c 'import sys, json; print(json.load(sys.stdin).get("version", ""))' 2>/dev/null)" || version=""
    if ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" >/dev/null 2>&1; then
        files="$(ac_list_files 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
items = d.get("files") if isinstance(d, dict) else d
print(len(items if isinstance(items, list) else (d.get("items") or [])))' 2>/dev/null)" || files=-1
    fi
    printf '%s|%s' "${version:-none}" "${files:--1}"
}

# rb_verdict LABEL 1|0 DETAIL — PASS when the computed condition is 1, FAIL with DETAIL otherwise.
rb_verdict() {
    if [[ "$2" == "1" ]]; then as_record PASS "$1"; else as_record FAIL "$1" "$3"; fi
}

# Phase 14b: the documented outcome of `update --rollback` on a cross-topology hop, against the
# RUNNING TO stack: it refuses, exits non-zero, and changes nothing. Asked twice: plainly (the
# schema check refuses first, the database being at the TO head) and with --force-downgrade, which
# skips the schema check and must still be refused by the missing-image / data-service guards.
rb_phase_14b_cross_topology_rollback() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    local added
    added="$(rb_repos_the_to_adds "$FROM_VERSION")" || gr_die "cannot read ${FROM_VERSION}'s compose files to choose the rollback branch"
    if [[ -z "$added" ]]; then
        printf '\n## Rollback branch: same topology\n\n%s publishes every app image %s names; phases 15-16 rehearse the full restore + `update --rollback`.\n\n' \
            "$FROM_VERSION" "$LOCAL_IMAGE_TAG" >>"$TEST_REPORT_FILE"
        return 0
    fi
    printf '\n## Rollback branch: cross-topology\n\n%s publishes no %s. `update --rollback` must refuse and leave the running %s stack untouched (phase 14b, B-1..B-8); the restored-data checks of phase 16 are not applicable.\n\n' \
        "$FROM_VERSION" "${added//$'\n'/, }" "$LOCAL_IMAGE_TAG" >>"$TEST_REPORT_FILE"

    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    local stage="$TEST_ROOT/rollback" plain="" forced="" plain_rc=0 forced_rc=0
    local stack_before rows_before api_before stack_after rows_after api_after env_tag front
    stack_before="$(rb_stack_snapshot)"
    rows_before="$(rb_media_rows)"
    api_before="$(rb_api_state)"
    pushd "$stage" >/dev/null || gr_die "no staged rollback tree at $stage"
    gr_log "running './opentranscribe.sh update --rollback' (and with --force-downgrade) — expected to refuse"
    plain="$(./opentranscribe.sh update --rollback 2>&1)" || plain_rc=$?
    forced="$(./opentranscribe.sh update --rollback --force-downgrade 2>&1)" || forced_rc=$?
    popd >/dev/null || true
    printf '%s\n\n--- with --force-downgrade ---\n%s\n' "$plain" "$forced" >"$TEST_ROOT/rollback-output.txt"
    stack_after="$(rb_stack_snapshot)"
    rows_after="$(rb_media_rows)"
    api_after="$(rb_api_state)"

    rb_verdict "B-1: update --rollback refuses (non-zero exit), plain and with --force-downgrade" \
        "$((plain_rc != 0 && forced_rc != 0))" "exit codes: plain=$plain_rc forced=$forced_rc"
    env_tag="$(python3 "$REPO_ROOT/scripts/lib/env_reader.py" "$stage/.env" OT_IMAGE_TAG)"
    as_assert_eq "B-2: .env still pins OT_IMAGE_TAG to TO after the refusal" "$LOCAL_IMAGE_TAG" "$env_tag"
    local named=0
    if [[ "$forced" == *"could not be pulled and are not available locally"* && "$forced" == *":${FROM_VERSION}"* ]] ||
        [[ "$forced" == *"cannot open data written by"* ]]; then
        named=1
    fi
    rb_verdict "B-3: the forced attempt names the missing ${FROM_VERSION} image or the data-service downgrade" \
        "$named" "see $TEST_ROOT/rollback-output.txt"
    local present=0 rb_backend rb_frontend
    rb_backend="$(sc_container backend)"
    rb_frontend="$(sc_container frontend)"
    [[ -n "$rb_backend" && -n "$rb_frontend" && "$stack_before" == *" $rb_backend "* && "$stack_before" == *" $rb_frontend "* ]] && present=1
    rb_verdict "B-4: the stack has backend and frontend containers before the attempt" "$present" "$stack_before"
    as_assert_eq "B-4: every container of the stack is unchanged (id, name, image, state)" "$stack_before" "$stack_after"
    as_assert_eq "B-5: /api/version and the file list are unchanged" "$api_before" "$api_after"
    local serving=0 version="${api_after%%|*}" files="${api_after##*|}"
    [[ ("$version" == "${LOCAL_IMAGE_TAG#v}" || "$version" == "$LOCAL_IMAGE_TAG") && "$files" =~ ^[0-9]+$ && "$files" -ge 1 ]] && serving=1
    rb_verdict "B-6: the running backend still reports TO and serves files" "$serving" "version=$version files=$files"
    local intact=0
    [[ -n "$rows_before" && "$rows_before" == "$rows_after" ]] && intact=1
    rb_verdict "B-7: media_file rows are unchanged (data intact)" "$intact" "rows before/after differ or none were read"
    front="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://localhost:${TEST_FRONTEND_PORT}/" 2>/dev/null)" || front="000"
    as_assert_eq "B-8: frontend still reachable after the refusal" "200" "$front"
}
