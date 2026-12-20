#!/bin/bash
# Self-test for lib/backup-checks.sh: proves the encrypted-artifact check can FAIL.
#
# The stack part of the proof only runs in the upgrade rehearsal. This replaces gpg with a fake that
# reports a symmetric packet for files starting with "ENC", then plants the defects one at a time:
# a plain dump left beside the .gpg, SQL text inside the .gpg, a file gpg does not see as symmetric.
# Each must record a FAIL; the clean case must record none. No Docker, no stack, no network.
#
# Usage: ./scripts/release-tests/selftest-backup-checks.sh
# Exit:  0 every case behaved - 1 a case did not

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d -t ot-bc-selftest.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
export TEST_REPORT_FILE="$TMP/REPORT.md"

mkdir -p "$TMP/bin"
cat >"$TMP/bin/gpg" <<'FAKE'
#!/bin/bash
# fake gpg: only `--list-packets --batch FILE`; a file beginning with ENC is symmetric
file="${*: -1}"
if [[ "$(head -c 3 "$file")" == "ENC" ]]; then
    echo ":symkey enc packet: version 4, cipher 9, s2k 3"
else
    echo "gpg: no valid OpenPGP data found."
fi
FAKE
chmod +x "$TMP/bin/gpg"
export PATH="$TMP/bin:$PATH"

# shellcheck source=lib/assertions.sh
source "$SCRIPT_DIR/lib/assertions.sh"
# shellcheck source=lib/backup-checks.sh
source "$SCRIPT_DIR/lib/backup-checks.sh"
# shellcheck source=scripts/lib/selftest.sh
source "$SCRIPT_DIR/../lib/selftest.sh"

# run_case FILE: runs the check and leaves the FAIL verdicts it added in GAINED (no subshell, so the counter is real).
LAST_FAIL=0
GAINED=0
run_case() {
    bc_assert_encrypted_artifact case "$1"
    GAINED=$((${as_fail:-0} - LAST_FAIL))
    LAST_FAIL=${as_fail:-0}
}

# Clean: encrypted bytes, no plain sibling.
clean="$TMP/clean/dump.sql.gpg"
mkdir -p "$TMP/clean"
printf 'ENC\001binary' >"$clean"
run_case "$clean"
[[ "$GAINED" == 0 ]] && ok "clean encrypted dump records no FAIL" || bad "clean encrypted dump records no FAIL"

# Planted plain dump beside the encrypted one.
planted="$TMP/planted/dump.sql.gpg"
mkdir -p "$TMP/planted"
printf 'ENC\001binary' >"$planted"
printf -- '-- PostgreSQL database dump\n' >"$TMP/planted/dump.sql"
run_case "$planted"
[[ "$GAINED" -ge 1 ]] && ok "a plain dump left on disk fails the check" || bad "a plain dump left on disk fails the check"

# SQL text where ciphertext should be.
sqlgpg="$TMP/sqlgpg/dump.sql.gpg"
mkdir -p "$TMP/sqlgpg"
printf -- '-- PostgreSQL database dump\nCREATE TABLE t();\n' >"$sqlgpg"
run_case "$sqlgpg"
[[ "$GAINED" -ge 2 ]] && ok "readable SQL inside the .gpg fails two checks" || bad "readable SQL inside the .gpg fails two checks"

# Not a symmetric packet.
junk="$TMP/junk/dump.sql.gpg"
mkdir -p "$TMP/junk"
printf 'XYZ\001binary' >"$junk"
run_case "$junk"
[[ "$GAINED" -ge 1 ]] && ok "a file gpg does not see as symmetric fails the check" || bad "a file gpg does not see as symmetric fails the check"

echo "passed: $ST_PASS failed: $ST_FAIL"
[[ "$ST_FAIL" == 0 ]]
