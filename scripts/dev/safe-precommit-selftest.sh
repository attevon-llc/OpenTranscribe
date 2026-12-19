#!/bin/bash
# Self-test for safe-precommit.sh (issue #434). Never touches the real .mutation/ or the
# real pre-commit lock, and never invokes the real pre-commit -- SAFE_PRECOMMIT_DRY_RUN=1
# makes the wrapper report what it WOULD run instead.
set -euo pipefail

# Hooks export GIT_DIR and friends (githooks(5)); a scratch `git init` would otherwise act on the
# REAL repository. Names come from `git rev-parse --local-env-vars`.
while read -r _git_local_var; do unset "$_git_local_var"; done < <(git rev-parse --local-env-vars)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WRAPPER="$SCRIPT_DIR/safe-precommit.sh"

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

pass=0
fail=0

# case()'s exit-code assertion needs the wrapper's real exit code, but `set -e` would abort
# the whole selftest on the first expected failure -- capture it explicitly instead.
run_case() {
    local desc="$1" expect_rc="$2"; shift 2
    local rc=0 out_file="$TMP_ROOT/out.$$"
    "$@" >"$out_file" 2>&1 || rc=$?
    if [[ "$rc" -eq "$expect_rc" ]]; then
        echo "  ok   - $desc (rc=$rc)"
        pass=$((pass + 1))
    else
        echo "  FAIL - $desc (expected rc=$expect_rc, got rc=$rc)"
        sed 's/^/         | /' "$out_file"
        fail=$((fail + 1))
    fi
    rm -f "$out_file"
}

echo "safe-precommit selftest"

# --- Case: no locks held -> guards pass, dry run reports what it would do ---------------
CASE1="$TMP_ROOT/case1"
mkdir -p "$CASE1/mutation" "$CASE1/git"
OT_MUTATION_OUT_DIR="$CASE1/mutation" OT_PRECOMMIT_LOCK="$CASE1/git/lock" \
    SAFE_PRECOMMIT_DRY_RUN=1 \
    run_case "clean state: guards clear" 0 \
    "$WRAPPER" run --all-files

# --- Case: a verify lock FILE exists but is not actually held -> must still pass --------
# (verify_survivor's lock files are gitignored and linger empty after every clean run;
# existence alone must not be read as "in progress", or every commit after any mutation
# run ever refuses forever.)
CASE2="$TMP_ROOT/case2"
mkdir -p "$CASE2/mutation" "$CASE2/git"
: >"$CASE2/mutation/.verify-lockout.lock"
OT_MUTATION_OUT_DIR="$CASE2/mutation" OT_PRECOMMIT_LOCK="$CASE2/git/lock" \
    SAFE_PRECOMMIT_DRY_RUN=1 \
    run_case "stale unheld verify lock file: guards clear" 0 \
    "$WRAPPER" run --all-files

# --- Case: a verify lock IS held by another process -> refuse ---------------------------
CASE3="$TMP_ROOT/case3"
mkdir -p "$CASE3/mutation" "$CASE3/git"
LOCKFILE="$CASE3/mutation/.verify-lockout.lock"
: >"$LOCKFILE"
(
    exec {holder_fd}>"$LOCKFILE"
    flock "$holder_fd"
    sleep 5
) &
holder_pid=$!
# Give the background holder time to actually acquire the flock before racing it.
for _ in $(seq 1 50); do
    if ! flock -n -w 0 "$LOCKFILE" true 2>/dev/null; then
        break
    fi
    sleep 0.1
done
OT_MUTATION_OUT_DIR="$CASE3/mutation" OT_PRECOMMIT_LOCK="$CASE3/git/lock" \
    SAFE_PRECOMMIT_DRY_RUN=1 \
    run_case "verify lock actively held: refuses" 3 \
    "$WRAPPER" run --all-files
kill "$holder_pid" 2>/dev/null || true
wait "$holder_pid" 2>/dev/null || true

# --- Case: precommit lock already held by "another instance" -> refuse -----------------
CASE4="$TMP_ROOT/case4"
mkdir -p "$CASE4/mutation" "$CASE4/git"
PLOCK="$CASE4/git/lock"
: >"$PLOCK"
(
    exec {holder_fd}>"$PLOCK"
    flock "$holder_fd"
    sleep 5
) &
holder_pid=$!
for _ in $(seq 1 50); do
    if ! flock -n -w 0 "$PLOCK" true 2>/dev/null; then
        break
    fi
    sleep 0.1
done
OT_MUTATION_OUT_DIR="$CASE4/mutation" OT_PRECOMMIT_LOCK="$PLOCK" \
    SAFE_PRECOMMIT_DRY_RUN=1 \
    run_case "concurrent safe-precommit: refuses" 3 \
    "$WRAPPER" run --all-files
kill "$holder_pid" 2>/dev/null || true
wait "$holder_pid" 2>/dev/null || true

# --- Case: the DEFAULT lock path resolves inside a git WORKTREE -------------------------
# Every case above overrides OT_PRECOMMIT_LOCK, which is exactly why the default path could
# be broken and this file stay green: the wrapper derived it as "$REPO_ROOT/.git/...", and
# in a worktree `.git` is a FILE, so `mkdir -p` died with "File exists" and the wrapper was
# unusable in the checkout style CLAUDE.md tells you to work in. This case therefore leaves
# OT_PRECOMMIT_LOCK UNSET, which is the whole point of it.
CASE6="$TMP_ROOT/case6"
mkdir -p "$CASE6/mutation"
git init -q "$CASE6/main"
git -C "$CASE6/main" -c user.email=selftest@example.com -c user.name=selftest \
    commit -q --allow-empty -m "root"
git -C "$CASE6/main" worktree add -q -b selftest-wt "$CASE6/wt" >/dev/null 2>&1
mkdir -p "$CASE6/wt/scripts/dev"
cp "$WRAPPER" "$CASE6/wt/scripts/dev/safe-precommit.sh"

[[ -f "$CASE6/wt/.git" ]] || {
    echo "  FAIL - fixture: worktree .git is not a file"
    fail=$((fail + 1))
}

OT_MUTATION_OUT_DIR="$CASE6/mutation" SAFE_PRECOMMIT_DRY_RUN=1 \
    run_case "inside a git worktree, default lock path: guards clear" 0 \
    "$CASE6/wt/scripts/dev/safe-precommit.sh" run --all-files

# ...and the lock must land in the worktree's OWN git dir, not the shared common dir:
# serialising lanes that cannot interfere would throw away the isolation worktrees exist for.
wt_git_dir="$(git -C "$CASE6/wt" rev-parse --absolute-git-dir)"
if [[ -e "$wt_git_dir/safe-precommit.lock" ]]; then
    echo "  ok   - worktree lock is per-worktree, not in the shared common dir"
    pass=$((pass + 1))
else
    echo "  FAIL - no lock at $wt_git_dir/safe-precommit.lock"
    fail=$((fail + 1))
fi

# --- Case: no arguments -> usage error, not a silent no-op ------------------------------
CASE5="$TMP_ROOT/case5"
mkdir -p "$CASE5/mutation" "$CASE5/git"
OT_MUTATION_OUT_DIR="$CASE5/mutation" OT_PRECOMMIT_LOCK="$CASE5/git/lock" \
    run_case "no arguments: usage error" 2 \
    "$WRAPPER"

echo
echo "$pass passed, $fail failed"
if [[ "$fail" -gt 0 ]]; then
    exit 1
fi
