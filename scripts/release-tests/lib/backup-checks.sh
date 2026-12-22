#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: the encrypted and scheduled backup restore proof.
# Defines functions only; needs the caller's libs (assertions, api-client, db-snapshot, guardrails).
#
# Two proofs, each ending in "restore, then the content digest equals the digest taken before the backup":
#   encrypted  `backup --encrypt --passphrase-file` (gpg batch mode, GnuPG manual "Unattended usage of GPG")
#              leaves no plain dump, a symmetric gpg packet, rejects a wrong passphrase file untouched.
#   scheduled  the in-app backup (admin API, pg_dump --format=custom), plain and with in-app gpg encryption,
#              fetched the documented way (docs-site/docs/operations/restore.md) and restored by the script.

set -euo pipefail

BC_PASSPHRASE="release-test-backup-passphrase"
BC_WRONG_PASSPHRASE="release-test-WRONG-passphrase"

# bc_assert_encrypted_artifact LABEL GPG_FILE
#   Pure file checks (no stack): no plain dump beside it, the first bytes are not SQL, and gpg sees a
#   symmetrically encrypted packet.
bc_assert_encrypted_artifact() {
    local label="$1" file="$2"
    local plain="${file%.gpg}"
    if [[ -e "$plain" ]]; then
        as_record FAIL "$label: no plain dump left on disk" "found $plain"
    else
        as_record PASS "$label: no plain dump left on disk"
    fi
    local head_bytes packets
    head_bytes="$(head -c 200 "$file" | LC_ALL=C tr -c '[:print:]\n' '.')"
    if [[ "$head_bytes" == *'-- PostgreSQL database dump'* ]]; then
        as_record FAIL "$label: first bytes are not readable SQL" "$file starts with a pg_dump header"
    else
        as_record PASS "$label: first bytes are not readable SQL"
    fi
    packets="$(gpg --list-packets --batch "$file" 2>&1 || true)"
    if [[ "$packets" == *'symkey enc packet'* ]]; then
        as_record PASS "$label: gpg reports a symmetrically encrypted packet"
    else
        as_record FAIL "$label: gpg reports a symmetrically encrypted packet" "gpg --list-packets found none in $file"
    fi
}

# bc_write_passphrase_file PATH TEXT: owner-only file, text never on a command line.
bc_write_passphrase_file() {
    (
        umask 077
        printf '%s' "$2" >"$1"
    )
}

bc_psql() {
    docker exec "$1" psql -tA -U postgres opentranscribe -c "$2" | tr -d '[:space:]'
}

# bc_restore_and_compare LABEL MANAGER_DIR PASSFILE_OR_EMPTY DUMP FINGERPRINT_DIR
#   Mutates one media_file row, restores DUMP through the shipped script, asserts the digest is back.
bc_restore_and_compare() {
    local label="$1" manager_dir="$2" passfile="$3" dump="$4" want_dir="$5"
    local pg
    pg="$(sc_container postgres)"
    bc_psql "$pg" "UPDATE media_file SET filename = filename || '-mutated' WHERE id = (SELECT min(id) FROM media_file); SELECT 1;" >/dev/null
    local args=(--yes)
    [[ -n "$passfile" ]] && args+=(--passphrase-file "$passfile")
    local rc=0
    (cd "$manager_dir" && ./opentranscribe.sh restore "${args[@]}" "$dump") >"$manager_dir/restore-$label.log" 2>&1 || rc=$?
    as_assert_eq "$label: restore exits 0" "0" "$rc"
    # Same alembic head, so the script restarts the services itself; wait for the API before the next step.
    ac_wait_for_health 900
    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" >/dev/null 2>&1 || true
    local got_dir="$manager_dir/fp-$label"
    dbs_fingerprint "$pg" postgres opentranscribe "$got_dir"
    dbs_diff_fingerprints "$want_dir" "$got_dir" "$label" media_file || true
}

bc_check_encrypted() {
    local manager_dir="$1" pg
    pg="$(sc_container postgres)"
    local want="$manager_dir/fp-before-encrypted"
    dbs_fingerprint "$pg" postgres opentranscribe "$want"

    local good="$manager_dir/bc-pass-good" bad="$manager_dir/bc-pass-bad"
    bc_write_passphrase_file "$good" "$BC_PASSPHRASE"
    bc_write_passphrase_file "$bad" "$BC_WRONG_PASSPHRASE"

    local rc=0
    (cd "$manager_dir" && ./opentranscribe.sh backup --encrypt --passphrase-file "$good") >"$manager_dir/backup-encrypted.log" 2>&1 || rc=$?
    as_assert_eq "encrypted backup: backup --encrypt --passphrase-file exits 0" "0" "$rc"
    local dump
    dump="$(ls -t "$manager_dir"/backups/opentranscribe_backup_*.sql.gpg 2>/dev/null | head -n 1 || true)"
    [[ -n "$dump" ]] || {
        as_record FAIL "encrypted backup: a .gpg dump was written" "none under $manager_dir/backups"
        return 0
    }
    bc_assert_encrypted_artifact "encrypted backup" "$dump"

    local before_wrong
    before_wrong="$(bc_psql "$pg" "SELECT count(*) FROM media_file;")"
    rc=0
    (cd "$manager_dir" && ./opentranscribe.sh restore --yes --passphrase-file "$bad" "$dump") >"$manager_dir/restore-wrong.log" 2>&1 || rc=$?
    as_assert_ne "encrypted backup: restore with a wrong passphrase file fails" "0" "$rc"
    as_assert_eq "encrypted backup: a failed restore changed nothing" "$before_wrong" "$(bc_psql "$pg" "SELECT count(*) FROM media_file;")"

    bc_restore_and_compare "encrypted restore" "$manager_dir" "$good" "$dump" "$want"
}

# bc_run_scheduled LABEL ENCRYPT(true|false): one admin-API backup run, then returns the host path of the dump.
bc_run_scheduled() {
    local encrypt="$1" cfg
    cfg="{\"enabled\":true,\"encrypt\":${encrypt}"
    if [[ "$encrypt" == true ]]; then
        # The worker that runs the backup reads the passphrase from the mounted destination
        # (/backups/.passphrase, as docker-compose.backup.yml documents), not from the backend container.
        # The host copy is for the restore, which passes it to the manager as a file, never an argument.
        bc_write_passphrase_file "$BC_HOST_PASS" "$BC_PASSPHRASE"
        bc_write_passphrase_file "$TEST_ROOT/scheduled-backups/.passphrase" "$BC_PASSPHRASE"
        cfg+=",\"passphrase_file\":\"/backups/.passphrase\""
    fi
    cfg+="}"
    ac_curl -X PUT -H 'Content-Type: application/json' -d "$cfg" "$API_BASE/admin/backup" >/dev/null || return 1
    ac_curl -X POST "$API_BASE/admin/backup/run" >/dev/null || return 1
    local i status=""
    for ((i = 0; i < 90; i++)); do
        status="$(ac_curl "$API_BASE/admin/backup/status" | python3 -c 'import sys,json; r=(json.load(sys.stdin).get("last_result") or {}); print(r.get("status","") + "|" + (r.get("filename") or ""))')" || status=""
        [[ "$status" == success\|?* || "$status" == ok\|?* ]] && break
        sleep 5
    done
    BC_DUMP_NAME="${status#*|}"
    [[ -n "$BC_DUMP_NAME" ]]
}

# bc_enable_scheduled_backup_overlay: the in-app scheduled backup writes to /backups, which only the opt-in
# backup overlay mounts (BACKUP_OVERLAY_ENABLED); without it the run skips by design. Turn it on the way a
# user does, in the install's .env, and restart through that install's own manager.
bc_enable_scheduled_backup_overlay() {
    local install="$TEST_ROOT/after" host="$TEST_ROOT/scheduled-backups" kv key
    mkdir -p "$host/opensearch-snapshots"
    chmod 0777 "$host" "$host/opensearch-snapshots"
    for kv in "BACKUP_OVERLAY_ENABLED=true" "BACKUP_HOST_PATH=$host"; do
        key="${kv%%=*}"
        if grep -q "^${key}=" "$install/.env"; then
            sed -i "s|^${key}=.*|${kv}|" "$install/.env"
        else
            printf '%s\n' "$kv" >>"$install/.env"
        fi
    done
    pushd "$install" >/dev/null
    ./opentranscribe.sh restart >"$TEST_ROOT/backup-overlay-restart.log" 2>&1 || {
        popd >/dev/null
        return 1
    }
    popd >/dev/null
    ac_wait_for_health 900
}

bc_check_scheduled() {
    local manager_dir="$1" pg backend
    pg="$(sc_container postgres)"
    backend="$(sc_container backend)"
    BC_HOST_PASS="$manager_dir/bc-pass-scheduled"
    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" || {
        as_record FAIL "scheduled backup: admin login" "login failed"
        return 0
    }
    local mode
    for mode in false true; do
        local label="scheduled backup (in-app encryption=$mode)"
        local want="$manager_dir/fp-before-scheduled-$mode"
        dbs_fingerprint "$pg" postgres opentranscribe "$want"
        if ! bc_run_scheduled "$mode"; then
            as_record FAIL "$label: run reached success" "no successful last_result.filename after 450 s"
            continue
        fi
        as_record PASS "$label: run reached success"
        # The documented way to fetch a local-destination dump: copy it out of the backend's /backups.
        local dump="$manager_dir/backups/$BC_DUMP_NAME"
        mkdir -p "$manager_dir/backups"
        if ! docker cp "$backend:/backups/$BC_DUMP_NAME" "$dump"; then
            as_record FAIL "$label: dump fetched from the destination" "docker cp of /backups/$BC_DUMP_NAME failed"
            continue
        fi
        local pass=""
        if [[ "$mode" == true ]]; then
            pass="$BC_HOST_PASS"
            bc_assert_encrypted_artifact "$label" "$dump"
        fi
        bc_restore_and_compare "$label restore" "$manager_dir" "$pass" "$dump" "$want"
    done
}

# phase_bc_backup_checks: the release-test phase (test-upgrade.sh).
phase_bc_backup_checks() {
    local manager_stage
    manager_stage="$(_stage_manager_at "$TEST_ROOT/after")"
    gr_assert_not_repo_cwd "$manager_stage"
    local pg
    pg="$(sc_container postgres)"
    gr_assert_target_is_test_database "$pg" opentranscribe "$TEST_ROOT/after/.env"
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    bc_check_encrypted "$manager_stage"
    if ! bc_enable_scheduled_backup_overlay; then
        as_record FAIL "scheduled backup: overlay enabled and the app restarted" \
            "see $TEST_ROOT/backup-overlay-restart.log"
        return 0
    fi
    # The overlay changes the compose project, so the restore recreates containers: that must run from the
    # real install (which has secrets/ and every overlay), not from the cut-down staged manager.
    bc_check_scheduled "$TEST_ROOT/after"
}
