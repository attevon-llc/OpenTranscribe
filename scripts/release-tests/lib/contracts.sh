#!/bin/bash
# The user contracts of an upgraded install (plan 04, C2, C3, C4, C10), checked in Scenario B.
#
# The surface (subcommands, flags, installer names, base file, volumes, bind roots) is read from
# the install's own files by lib/contract_surface.py, the extractor the unit test
# backend/tests/unit/tooling/test_user_contracts.py uses on the tree. The snapshots it is held to:
#   backend/tests/unit/snapshots/contracts/v0.6.1.txt   what the last release gave its users
#   backend/tests/unit/snapshots/contracts/current.txt  what this tree had when last refreshed
# An entry of a snapshot that the install no longer has is a FAIL naming it: a removed subcommand
# or flag, a renamed volume. A new entry is not a failure (a contract grows).
#
# Sourced by test-upgrade.sh. Needs as_record (lib/assertions.sh), gr_log, REPO_ROOT.
#   ct_missing_entries SNAPSHOT SURFACE   print each SNAPSHOT line SURFACE lacks
#   ct_assert_surfaces LABEL INSTALL_DIR [SETUP_SCRIPT]

CT_EXTRACTOR="${CT_EXTRACTOR:-${REPO_ROOT:?REPO_ROOT unset}/scripts/release-tests/lib/contract_surface.py}"
CT_SNAPSHOT_DIR="${CT_SNAPSHOT_DIR:-${REPO_ROOT}/backend/tests/unit/snapshots/contracts}"

# Both inputs are sorted text, one entry per line.
ct_missing_entries() {
    LC_ALL=C comm -23 <(LC_ALL=C sort -u "$1") <(LC_ALL=C sort -u "$2")
}

# ct_assert_surfaces LABEL INSTALL_DIR [SETUP_SCRIPT]
#   SETUP_SCRIPT is the installer the C3 surface is read from; an install dir does not keep one, so it
#   defaults to the installer copy the rehearsal serves, else the tree's.
ct_assert_surfaces() {
    local label="$1" dir="$2" setup="${3:-${OT_REHEARSE_INSTALLER:-$REPO_ROOT/setup-opentranscribe.sh}}"
    local surface snapshot name missing
    surface="$(mktemp "${TMPDIR:-/tmp}/ot-contract-surface.XXXXXX")"
    if ! python3 "$CT_EXTRACTOR" --manager "$dir/opentranscribe.sh" --common "$dir/scripts/lib/common.sh" \
        --setup "$setup" --compose "$dir/docker-compose.yml" >"$surface"; then
        as_record FAIL "${label}: contract surface (C2, C3, C4, C10) read from the install" \
            "$CT_EXTRACTOR could not read $dir"
        rm -f "$surface"
        return 0
    fi
    for snapshot in "$CT_SNAPSHOT_DIR"/*.txt; do
        name="$(basename "$snapshot" .txt)"
        missing="$(ct_missing_entries "$snapshot" "$surface" | tr '\n' ';')"
        if [[ -z "$missing" ]]; then
            as_record PASS "${label}: every ${name} contract entry is still in the install ($(wc -l <"$snapshot") entries)"
        else
            as_record FAIL "${label}: every ${name} contract entry is still in the install" "missing: ${missing%;}"
        fi
    done
    rm -f "$surface"
}
