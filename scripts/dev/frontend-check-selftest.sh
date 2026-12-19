#!/bin/bash
# Self-test for scripts/dev/frontend-check.sh (speed plan H-5: parallel steps).
#
# Runs the real script against a throwaway project root whose `npm` / `npx` are stubs, so no
# node_modules, build or test run is needed. Proves that
#   1. with every step green the script exits 0,
#   2. a planted failure in EACH step (eslint, i18n, svelte-check, vitest, auditor self-test,
#      test audit, vite build) still fails the script, and names that step,
#   3. svelte-check, vitest and vite build really overlap (they are background jobs).
#
# Usage: scripts/dev/frontend-check-selftest.sh [path/to/frontend-check.sh]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_UNDER_TEST="$(realpath "${1:-$HERE/frontend-check.sh}")"
ROOT_REPO="$(cd "$HERE/../.." && pwd)"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/ot-fcheck-selftest.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/root/scripts/dev" "$WORK/root/scripts/lib" "$WORK/root/frontend/node_modules" \
    "$WORK/root/frontend/.svelte-kit" "$WORK/bin" "$WORK/events"
cp "$SCRIPT_UNDER_TEST" "$WORK/root/scripts/dev/frontend-check.sh"
cp "$ROOT_REPO/scripts/lib/log.sh" "$WORK/root/scripts/lib/log.sh"

# One stub for npm and npx. It names the step from its arguments, records start/end times, sleeps
# briefly so overlap is observable, and fails when FAIL_STEP names it.
cat >"$WORK/bin/npm" <<'STUB'
#!/bin/bash
args="$*"
case "$args" in
    *"run lint"*) step=eslint ;;
    *"check:i18n"*) step=i18n ;;
    *"test:coverage"*) step=vitest ;;
    *"test:audit:selftest"*) step=audit-selftest ;;
    *"test:audit"*) step=audit ;;
    *"run build"*) step=build ;;
    *) echo "unexpected npm call: $args" >&2; exit 99 ;;
esac
date +%s.%N >"$EVENTS/$step.start"
sleep "${STEP_SLEEP:-0}"
date +%s.%N >"$EVENTS/$step.end"
[ "${FAIL_STEP:-}" = "$step" ] && { echo "planted failure in $step" >&2; exit 1; }
exit 0
STUB
cat >"$WORK/bin/npx" <<'STUB'
#!/bin/bash
case "$*" in
    *"svelte-kit sync"*) exit 0 ;;
    *svelte-check*) step=svelte-check ;;
    *) echo "unexpected npx call: $*" >&2; exit 99 ;;
esac
date +%s.%N >"$EVENTS/$step.start"
sleep "${STEP_SLEEP:-0}"
date +%s.%N >"$EVENTS/$step.end"
[ "${FAIL_STEP:-}" = "$step" ] && { echo "planted failure in $step" >&2; exit 1; }
exit 0
STUB
chmod +x "$WORK/bin/npm" "$WORK/bin/npx"

fails=0
run_check() { # $1 = FAIL_STEP ("" for none), $2 = STEP_SLEEP; output in $WORK/out, rc in $rc
    rm -f "$WORK/events"/*
    rc=0
    PATH="$WORK/bin:$PATH" EVENTS="$WORK/events" FAIL_STEP="$1" STEP_SLEEP="$2" \
        "$WORK/root/scripts/dev/frontend-check.sh" --no-claude >"$WORK/out" 2>&1 || rc=$?
}
expect() { # $1 = description, $2 = condition result (0 ok)
    if [ "$2" -eq 0 ]; then echo "PASS: $1"; else
        echo "FAIL: $1"
        fails=$((fails + 1))
    fi
}

run_check "" 0
expect "all steps green exits 0" "$([ "$rc" -eq 0 ] && echo 0 || echo 1)"

for pair in "eslint:eslint" "i18n:i18n parity" "svelte-check:svelte-check" "vitest:vitest" \
    "audit-selftest:test-auditor self-test" "audit:test-quality audit" "build:vite build"; do
    step="${pair%%:*}"
    label="${pair#*:}"
    run_check "$step" 0
    ok=1
    if [ "$rc" -ne 0 ] && rg -q -- "$label.*failed|\\[.*\\] $label failed" "$WORK/out"; then ok=0; fi
    expect "planted failure in '$step' fails the script and names it" "$ok"
done

run_check "" 1
overlap=1
if [ -f "$WORK/events/vitest.start" ] && [ -f "$WORK/events/svelte-check.end" ] &&
    [ -f "$WORK/events/build.start" ] &&
    python3 -I -c '
import sys
e = sys.argv[1]
r = lambda n: float(open(f"{e}/{n}").read())
ok = r("vitest.start") < r("svelte-check.end") and r("build.start") < r("vitest.end") \
    and r("build.start") < r("svelte-check.end")
sys.exit(0 if ok else 1)' "$WORK/events"; then overlap=0; fi
expect "svelte-check, vitest and vite build overlap in time" "$overlap"

# Two failing steps: both reported, not just the first or the last.
rm -f "$WORK/events"/*
rc=0
PATH="$WORK/bin:$PATH" EVENTS="$WORK/events" FAIL_STEP="vitest" STEP_SLEEP=0 \
    "$WORK/root/scripts/dev/frontend-check.sh" --no-claude >"$WORK/out" 2>&1 || rc=$?
order_ok=1
if rg -q "svelte-check passed" "$WORK/out" && rg -q "vitest .* failed" "$WORK/out" &&
    rg -q "vite build passed" "$WORK/out"; then order_ok=0; fi
expect "a vitest failure does not hide the other steps' verdicts" "$order_ok"

[ "$fails" -eq 0 ] || {
    echo "$fails self-test case(s) failed"; exit 1
}
echo "frontend-check self-test: all cases passed"
