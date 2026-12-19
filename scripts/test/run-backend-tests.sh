#!/bin/bash
# Run the backend suite ONCE and keep everything it produced.
#
# WHY
#
# The suite takes ~4 minutes and pins the CPU. Re-running it to read a tally that
# scrolled past, or to find out which tests failed, is pure waste — the run
# already contained that information. This captures the full log AND a JUnit XML
# on the first invocation, prints the summary, and then answers every follow-up
# question from those artifacts.
#
# The re-report modes are the point: after a run, `--summary` and `--failures`
# answer from disk in ~50 ms, with no pytest involved. If you want to know what
# failed, or how many passed, ask THOSE — do not run the suite again.
#
# `-p no:warnings` is not cosmetic: this repo emits enough Pydantic deprecation
# warnings to push pytest's own summary line out of a `tail`, which is exactly how
# the tally got lost and the suite got re-run.
#
# Usage:
#   ./scripts/test/run-backend-tests.sh                  # full suite (no e2e)
#   ./scripts/test/run-backend-tests.sh tests/unit       # a subset
#   ./scripts/test/run-backend-tests.sh --summary        # re-report, no re-run
#   ./scripts/test/run-backend-tests.sh --require-fresh --summary
#                                                   # ...but refuse if the saved run is from a
#                                                   # different commit or older than
#                                                   # OT_SUMMARY_MAX_AGE_S (default 7200).
#                                                   # Accepted in ANY position, with an
#                                                   # optional explicit <sha> after it.
#   ./scripts/test/run-backend-tests.sh --failures       # list failures, no re-run
#   ./scripts/test/run-backend-tests.sh --affected [pytest args]   # DEV LOOP ONLY: pytest-testmon, only tests
#                                                   # whose code changed; never writes last.xml, never evidence
#   ./scripts/test/run-backend-tests.sh --log            # path to this checkout's latest full log
#
# Artifacts: $OT_TEST_OUT_DIR (default $OT_ARTIFACTS_DIR/backend-runs when that durable wave
# directory is set, else /tmp/ot-backend-tests) / <12-hex hash of this checkout's
# path> / {last.log,last.xml,last.meta, runs/<timestamp>-<pid>.{log,xml}}. The newest
# OT_TEST_KEEP_RUNS (default 10) runs of THIS checkout are kept; other checkouts are never touched.
#   ./scripts/test/run-backend-tests.sh --throwaway-db [--keep] [pytest args]
#                                                   # run against a private, disposable Postgres
#                                                   # (container ot-testdb-<random-hex>, tmpfs,
#                                                   # free loopback port, random password) migrated
#                                                   # with THIS checkout's alembic, so no dev stack
#                                                   # is needed and the schema matches the branch.
#                                                   # Works from any git worktree: a worktree with no
#                                                   # backend/venv borrows the main checkout's.
#                                                   # Accepted in ANY position; everything else is
#                                                   # forwarded to pytest verbatim. Ignored by
#                                                   # --summary / --failures / --log (they run no tests).
#                                                   # The container and temp dir are removed on every
#                                                   # exit (failure, INT, TERM); --keep leaves them and
#                                                   # prints the removal command. Exit codes: 2 misuse,
#                                                   # 3 precondition (docker, port, readiness), 4
#                                                   # migration failed, otherwise the run's (below). Only
#                                                   # Postgres is provisioned; MinIO/OpenSearch tests
#                                                   # skip (use `./opentr.sh start dev --fresh <name>`).
#                                                   # Engine: scripts/lib/throwaway-pg.sh.
#
# Exit codes of a run (not of --affected, which keeps pytest's own):
#   0   tests ran and none failed
#   1   the product failed: the run's JUnit names at least one failed or errored test
#   70  HARNESS FAILED: pytest ended non-zero (or with nothing run) and no test is recorded as
#       failed: no tests ran, a usage or internal error, an interrupted collection. One line
#       starting "HARNESS FAILED:" says which. 70 is sysexits.h EX_SOFTWARE; pytest's own 2-5 are
#       never passed on, because scripts/test/test-matrix.sh reads 3 as BLOCKED, 4 as an operator
#       abort and 5 as NOT MEASURED (a skip that returns 0).
#   A status above 5 is not pytest's (a signal is 128+N) and is passed on, with the same line.
#
# Exit codes of --summary: 0 the saved run passed · 1 it recorded a failure (or collected nothing)
#   · 5 NOT MEASURED: there is no saved run, or (--require-fresh) none from this commit made
#   within OT_SUMMARY_MAX_AGE_S, so there is no evidence about this tree either way.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT/backend" || exit 2

# "The harness failed", as opposed to "the product failed" (1). See the exit codes above.
EXIT_HARNESS=70
# No evidence about this tree (--summary): the standard contract's NOT MEASURED, which
# scripts/test/test-matrix.sh records as SKIP. Never 1, which says a recorded test failed.
EXIT_NOT_MEASURED=5

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# OT_TEST_OUT_DIR is the BASE dir. Artifacts live in a per-checkout subdirectory keyed by a hash of
# this checkout's toplevel path, so concurrent runs from different git worktrees can never
# overwrite each other, and `--summary` / `--failures` / `--log` only ever describe THIS checkout's
# last run (they previously read one shared last.* and re-reported another worktree's results).
# shellcheck source=../lib/artifacts-dir.sh
source "$SCRIPT_DIR/../lib/artifacts-dir.sh"
OUT_BASE="${OT_TEST_OUT_DIR:-$(artifacts_dir backend-runs /tmp/ot-backend-tests)}"
CHECKOUT_KEY="$(printf '%s' "$REPO_ROOT" | sha256sum | cut -c1-12)"
OUT_DIR="$OUT_BASE/$CHECKOUT_KEY"
KEEP_RUNS="${OT_TEST_KEEP_RUNS:-10}"
LOG="$OUT_DIR/last.log"
XML="$OUT_DIR/last.xml"
# Provenance of the published artifacts: which commit was checked out, and when. Without it
# `--summary` will happily re-report a run from any date against any tree — and did:
# scripts/test/test-matrix.sh's leg 1.2 is `--summary`, i.e. it runs NO tests, so on 2026-09-06 the
# matrix's "backend test summary" leg passed by reading a 986-byte, two-day-old artifact from
# a different commit. A gate whose evidence has no expiry is not a gate.
META="$OUT_DIR/last.meta"
# Each run writes to its own PID-scoped files and only publishes to last.* when
# it finishes. Without this, starting a short run while a long one is in flight
# has the short one overwrite last.* and then the reporting modes describe the
# WRONG run — which happened: a full-suite run was still going when a 16-test run
# clobbered its artifacts, so `--summary` reported 16 tests.
# Every run also keeps its OWN uniquely named files (timestamp + pid) under runs/, so the path
# printed at the end of a run stays valid after a later run replaces last.*.
RUN_ID="$(date +%Y%m%dT%H%M%S)-$$"
RUNS_DIR="$OUT_DIR/runs"
RUN_LOG="$RUNS_DIR/$RUN_ID.log"
RUN_XML="$RUNS_DIR/$RUN_ID.xml"
mkdir -p "$RUNS_DIR"
echo "$REPO_ROOT" >"$OUT_DIR/checkout-path"
# shellcheck source=../lib/throwaway-pg.sh
source "$SCRIPT_DIR/../lib/throwaway-pg.sh"
# An interrupted run never reaches the publish step below, so its PID-scoped files were left
# in $OUT_DIR for good (issue #1195). INT/TERM only, never EXIT: a finished run MOVES these
# files to last.*, and an EXIT trap removing them first would delete the evidence.
trap 'rm -f -- "$RUN_LOG" "$RUN_XML"; exit 130' INT
trap 'rm -f -- "$RUN_LOG" "$RUN_XML"; exit 143' TERM

# ── Reporting from the saved artifacts (no pytest) ─────────────────────────

# Refuse to re-report an artifact that does not describe the tree in front of us.
#
# Two independent conditions, either of which makes the summary a statement about something
# else: a different commit, or one older than OT_SUMMARY_MAX_AGE_S (uncommitted work moves the
# tree without moving the SHA, so age is the only thing that catches that). Missing metadata is
# a refusal too, not a pass — an artifact from before this check existed is exactly the case it
# was added for.
assert_summary_is_fresh() {
    local want_sha="$1"
    local max_age="${OT_SUMMARY_MAX_AGE_S:-7200}"
    if [[ ! -f "$META" ]]; then
        echo -e "${RED}NOT MEASURED: $XML has no $META beside it, so there is no evidence it" >&2
        echo -e "  describes this tree. Run the suite: $0${NC}" >&2
        return 1
    fi
    local ran_sha ran_epoch age
    ran_sha=$(sed -n 's/^sha=//p' "$META")
    ran_epoch=$(sed -n 's/^epoch=//p' "$META")
    age=$(($(date +%s) - ${ran_epoch:-0}))
    if [[ "$ran_sha" != "$want_sha" ]]; then
        echo -e "${RED}NOT MEASURED: the saved run is from commit ${ran_sha:-<unknown>}, the tree" >&2
        echo -e "  is at $want_sha. Re-reporting it would describe different code. Run: $0${NC}" >&2
        return 1
    fi
    if ((age > max_age)); then
        echo -e "${RED}NOT MEASURED: the saved run is ${age}s old (limit ${max_age}s, set" >&2
        echo -e "  OT_SUMMARY_MAX_AGE_S to change). Uncommitted work moves the tree without" >&2
        echo -e "  moving the SHA, so age is the only guard against that. Run: $0${NC}" >&2
        return 1
    fi
    echo -e "${GREEN}artifact is from ${ran_sha:0:12}, ${age}s ago${NC}" >&2
    return 0
}

report_summary() {
    [[ -f "$XML" ]] || {
        echo -e "${YELLOW}NOT MEASURED: no previous run at $XML. Run the suite: $0${NC}" >&2
        return "$EXIT_NOT_MEASURED"
    }
    if [[ -n "${REQUIRE_FRESH_SHA:-}" ]]; then
        assert_summary_is_fresh "$REQUIRE_FRESH_SHA" || return "$EXIT_NOT_MEASURED"
    fi
    python3 - "$XML" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
suites = root.findall(".//testsuite") or [root]
tot = fail = err = skip = 0
for s in suites:
    tot  += int(s.get("tests", 0))
    fail += int(s.get("failures", 0))
    err  += int(s.get("errors", 0))
    skip += int(s.get("skipped", 0))
passed = tot - fail - err - skip
time = sum(float(s.get("time", 0)) for s in suites)
# ZERO COLLECTED IS NOT A PASS. `(fail + err) == 0` is trivially true when the
# selection matched nothing, so this printed "PASS  0 passed" for a path typo —
# and `--summary` then exited 0 over it. That is the failure this whole suite's
# auditors exist to catch (issue #431: a gate that selects nothing is
# indistinguishable from a clean run), so the runner must not commit it itself.
# pytest's own exit 5 says the same thing, but only on the run path; the saved
# artifact has to carry the verdict too, because re-reporting is the point.
if tot == 0:
    print("EMPTY  0 tests collected — the selection matched nothing (check the paths; "
          "they are relative to backend/)")
    sys.exit(1)

status = "PASS" if (fail + err) == 0 else "FAIL"
print(f"{status}  {passed} passed, {fail} failed, {err} errors, {skip} skipped "
      f"({tot} total, {time:.1f}s)")
# Exit non-zero when the RECORDED run failed, so `--summary && something` cannot
# report success over a run with failures in it. Printing "FAIL" and exiting 0 is
# the same defect this suite keeps finding in the product: a green signal that
# means nothing. The run path below ignores this status, because there `rc` is
# pytest's own and is the more direct answer.
sys.exit(0 if (fail + err) == 0 else 1)
PY
}

report_failures() {
    [[ -f "$XML" ]] || {
        echo -e "${YELLOW}no previous run at $XML${NC}" >&2; return 1
    }
    python3 - "$XML" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
bad = []
for case in root.iter("testcase"):
    for kind in ("failure", "error"):
        node = case.find(kind)
        if node is not None:
            name = f"{case.get('classname','')}::{case.get('name','')}".lstrip(":")
            msg = (node.get("message") or "").strip().splitlines()
            bad.append((kind, name, msg[0][:180] if msg else ""))
if not bad:
    print("no failures in the last run")
else:
    print(f"{len(bad)} failing test(s):\n")
    for kind, name, msg in bad:
        print(f"  [{kind}] {name}")
        if msg:
            print(f"      {msg}")
PY
}

# `--require-fresh [<sha>]`: assert the saved artifact describes this tree. It may appear
# ANYWHERE in the argument list.
#
# It used to be honoured only as `$1`. So `--summary --require-fresh` — the natural order to
# write, and the one that reads as "summarise, and require it fresh" — parsed as a bare
# `--summary`, silently re-reporting an artifact of any age from any commit. A guard whose
# activation depends on argument ORDER is a guard that is sometimes simply absent, and the
# absence is invisible: the output of a run with the flag ignored is identical to the output
# of a run that passed it.
#
# The optional sha must LOOK like one (7-40 hex). Otherwise `--require-fresh tests/unit`
# consumes the path as a commit and then runs the whole suite instead of the subset asked for.
REQUIRE_FRESH=false
THROWAWAY_DB=false
KEEP_REQUESTED=false
AFFECTED=false
_ARGV=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --throwaway-db)
            THROWAWAY_DB=true; shift
            ;;
        --keep)
            KEEP_REQUESTED=true; shift
            ;;
        --affected)
            AFFECTED=true; shift
            ;;
        --require-fresh)
            REQUIRE_FRESH=true
            shift
            if [[ "${1:-}" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
                REQUIRE_FRESH_SHA="$1"; shift
            fi
            ;;
        *)
            _ARGV+=("$1"); shift
            ;;
    esac
done
set -- ${_ARGV[@]+"${_ARGV[@]}"}

if $REQUIRE_FRESH && [[ -z "${REQUIRE_FRESH_SHA:-}" ]]; then
    REQUIRE_FRESH_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null)"
    [[ -n "$REQUIRE_FRESH_SHA" ]] || {
        echo -e "${RED}--require-fresh: not a git checkout and no sha given${NC}" >&2; exit 2
    }
fi

if $KEEP_REQUESTED && ! $THROWAWAY_DB; then
    echo -e "${RED}--keep only applies to --throwaway-db${NC}" >&2; exit 2
fi
$KEEP_REQUESTED && tpg_keep

# --affected: dev loop only (pytest-testmon). Never publishes last.xml/last.meta, so --summary and
# --require-fresh can never present a selected subset as evidence. `--cov` forces testmon to
# --testmon-nocollect (testmon.org), so the combination is refused instead of silently selecting all.
AFFECTED_BANNER="AFFECTED-ONLY RUN (pytest-testmon): NOT EVIDENCE; the gate runs everything"
if $AFFECTED; then
    for _a in "$@"; do
        case "$_a" in --cov | --cov=* | --coverage | --cov-*)
            echo -e "${RED}--affected cannot be combined with $_a (testmon disables selection under coverage)${NC}" >&2
            exit 2
            ;;
        esac
    done
fi

case "${1:-}" in
    --summary)
        report_summary; exit $?
        ;;
    --failures)
        report_failures; exit $?
        ;;
    --log)
        echo "$LOG"; exit 0
        ;;
    # Print the WHOLE leading comment block, so a usage line added below is documented the day
    # it lands. This was `sed -n '2,28p' "$0"`, which was broken two ways at once: `$0` is
    # whatever the caller typed and this script has already `cd`-ed to backend/, so
    # `scripts/test/run-backend-tests.sh --help` died with "sed: can't read"; and the hardcoded
    # upper bound had already fallen behind the block it names, hiding `--log`.
    -h | --help)
        awk 'NR > 1 { if ($0 !~ /^#/) exit; sub(/^# ?/, ""); print }' \
            "$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
        exit 0
        ;;
esac

# ── Interpreter resolution (only needed to RUN; the modes above do not) ────

# A git worktree cannot use $REPO_ROOT/backend/venv: deploy/compose/dev/docker-compose.dev.yml
# declares an anonymous volume at /app/venv and /app binds ./backend, so Docker
# CREATES backend/venv on the host — empty and root-owned — in order to mount over
# it. Building a real venv there needs sudo to clear the stub and then duplicates a
# multi-gigabyte install for every worktree. OT_TEST_PYTHON lets a worktree borrow
# the main checkout's interpreter instead, which is the same environment CI and the
# gate use:
#
#   OT_TEST_PYTHON=/path/to/main/backend/venv/bin/python ./scripts/test/run-backend-tests.sh
#
# It must be a PYTHON, not a pytest: `python -m pytest` picks up the interpreter's
# own site-packages, whereas a pytest shim from another tree resolves its imports
# against wherever it was installed.
if [[ -n "${OT_TEST_PYTHON:-}" ]]; then
    if [[ ! -x "$OT_TEST_PYTHON" ]]; then
        echo -e "${RED}OT_TEST_PYTHON is set but not executable: $OT_TEST_PYTHON${NC}" >&2
        exit 2
    fi
    if ! "$OT_TEST_PYTHON" -c 'import pytest' 2>/dev/null; then
        echo -e "${RED}OT_TEST_PYTHON has no pytest: $OT_TEST_PYTHON${NC}" >&2
        echo -e "  Point it at a venv python that has the backend requirements installed." >&2
        exit 2
    fi
    PY_CMD=("$OT_TEST_PYTHON" -m pytest)
    echo -e "${BLUE}Using OT_TEST_PYTHON: $OT_TEST_PYTHON${NC}" >&2
else
    PY_CMD=("$REPO_ROOT/backend/venv/bin/pytest")
fi

# A worktree with no venv of its own borrows the main checkout's (the parent of the shared git
# dir): same environment CI and the gate use, without a multi-gigabyte install per worktree.
if [[ -z "${OT_TEST_PYTHON:-}" && ! -x "$REPO_ROOT/backend/venv/bin/pytest" ]]; then
    MAIN_ROOT="$(dirname "$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)")"
    if [[ -x "$MAIN_ROOT/backend/venv/bin/python" && "$MAIN_ROOT" != "$REPO_ROOT" ]] &&
        "$MAIN_ROOT/backend/venv/bin/python" -c 'import pytest' 2>/dev/null; then
        OT_TEST_PYTHON="$MAIN_ROOT/backend/venv/bin/python"
        PY_CMD=("$OT_TEST_PYTHON" -m pytest)
        echo -e "${BLUE}No backend/venv in this worktree; borrowing the main checkout's: $OT_TEST_PYTHON${NC}" >&2
    fi
fi

PY="$REPO_ROOT/backend/venv/bin/pytest"
if [[ -z "${OT_TEST_PYTHON:-}" && ! -x "$PY" ]]; then
    VENV_DIR="$REPO_ROOT/backend/venv"
    echo -e "${RED}missing $PY${NC}" >&2
    echo -e "  Or borrow another checkout's interpreter without building one here:" >&2
    echo -e "    ${GREEN}OT_TEST_PYTHON=/path/to/backend/venv/bin/python $0${NC}" >&2
    # `bare mountpoint` is by far the most common cause in a worktree and the least
    # guessable: deploy/compose/dev/docker-compose.dev.yml masks the host venv with an anonymous volume
    # at /app/venv, and because /app is a bind of ./backend, Docker has to CREATE
    # backend/venv on the host to mount over it. In a checkout that has no venv yet that
    # directory arrives empty and owned by root, so the failure looks like a corrupted
    # venv rather than one that was never created — and `python -m venv` into it fails
    # with a permission error that names neither Docker nor the override file.
    if [[ -d "$VENV_DIR" && ! -e "$VENV_DIR/bin/python" ]]; then
        owner=$(stat -c '%U' "$VENV_DIR" 2>/dev/null || echo "?")
        echo >&2
        echo -e "${YELLOW}$VENV_DIR exists but is empty (owner: $owner).${NC}" >&2
        echo -e "${YELLOW}The dev stack created it as a bare mount point, not a venv:${NC}" >&2
        echo -e "${YELLOW}  deploy/compose/dev/docker-compose.dev.yml has an anonymous volume at /app/venv,${NC}" >&2
        echo -e "${YELLOW}  and /app is a bind of ./backend, so Docker creates ./backend/venv${NC}" >&2
        echo -e "${YELLOW}  on the host if it is absent. Nothing is installed in it.${NC}" >&2
        echo >&2
        if [[ "$owner" != "$(id -un)" ]]; then
            echo -e "  It is owned by ${RED}$owner${NC}, so removing it needs elevation:" >&2
            echo -e "    ${GREEN}sudo rmdir '$VENV_DIR'${NC}" >&2
        else
            echo -e "    ${GREEN}rmdir '$VENV_DIR'${NC}" >&2
        fi
        echo -e "  then create the real venv:" >&2
        echo -e "    ${GREEN}cd '$REPO_ROOT/backend' && python3.11 -m venv venv${NC}" >&2
        echo -e "    ${GREEN}venv/bin/pip install -r requirements.txt${NC}" >&2
        echo -e "    ${GREEN}venv/bin/pip install pre-commit mypy ruff bandit${NC}" >&2
    fi
    # 3 = unmet precondition, the code --throwaway-db documents for "nothing to run with".
    if $THROWAWAY_DB; then exit 3; fi
    exit 2
fi

# The interpreter for everything that is not pytest (alembic, the drift check). PY_CMD[0] is a
# pytest shim on the default path, which cannot run `-m alembic` or a script.
PY_BIN="${OT_TEST_PYTHON:-$REPO_ROOT/backend/venv/bin/python}"

# Name the drift, never abort on it: a host venv that no longer matches the pins makes failures
# that are not the code's. check-venv-drift.py is optional so this script still works without it.
if [[ -f "$REPO_ROOT/scripts/guards/check-venv-drift.py" && -x "$PY_BIN" ]]; then
    "$PY_BIN" "$REPO_ROOT/scripts/guards/check-venv-drift.py" >&2 ||
        echo -e "${YELLOW}WARN: the test interpreter drifts from the pinned requirements (above); failures may not be the code's${NC}" >&2
fi

# ── Throwaway database (--throwaway-db) ────────────────────────────────────

if $THROWAWAY_DB; then
    # Installed before provisioning so a half-started container is still removed. The INT/TERM
    # handlers above `exit`, which fires this too; tpg_cleanup is idempotent and removes ONLY the
    # container this run created, by its exact name.
    trap tpg_cleanup EXIT
    tpg_size_tmpfs "$REPO_ROOT/backend" "$@"
    tpg_provision "$PY_BIN" "$REPO_ROOT/backend"
    rc=$?
    ((rc == 0)) || exit "$rc"
    # Migrated, so the xdist controller can build the shared plan world while the workers
    # collect (tests/fixtures/seed_cache.py, pytest_sessionstart). 0 turns it off.
    export OT_TEST_PREBUILD_SEEDS="${OT_TEST_PREBUILD_SEEDS:-1}"
fi

# ── Run ────────────────────────────────────────────────────────────────────

# ⚠️ `--gated` is GONE, and re-adding it is a regression. It exported
# RUN_PKI_TESTS / RUN_MFA_TESTS / RUN_LLM_TESTS / RUN_FEDRAMP_TESTS / RUN_FIPS_TESTS /
# RUN_AUTH_CONFIG_TESTS / RUN_ADVANCED_ADMIN_TESTS — seven variables that **no test reads**.
# The module-level `skipif` gates were removed from all eight security suites (each now opens
# `# Runs by DEFAULT. This module was gated behind RUN_<X>_TESTS...`) and the flag was left
# behind, so `--gated` and a bare run selected exactly the same tests while the extra output
# line claimed otherwise. Those suites are ordinary members of `tests/` now and need no flag.
# `backend/tests/unit/tooling/test_gate_run_env_vars_are_live.py` fails if any script in this family
# sets a `RUN_*` variable that no test reads through a live expression.
ARGS=("$@")
[[ ${#ARGS[@]} -gt 0 ]] || ARGS=(tests/ --ignore=tests/e2e)

echo -e "${BLUE}Running the backend suite once; artifacts in $OUT_DIR${NC}" >&2
SELECT_ARGS=()
if $AFFECTED; then
    # -forceselect: our addopts carry -m, which testmon treats as "no selection" unless forced.
    SELECT_ARGS=(--testmon --testmon-forceselect)
    echo -e "${YELLOW}$AFFECTED_BANNER${NC}" >&2
    echo -e "${YELLOW}(the first run in a checkout builds .testmondata, so it runs everything asked)${NC}" >&2
fi

"${PY_CMD[@]}" "${ARGS[@]}" ${SELECT_ARGS[@]+"${SELECT_ARGS[@]}"} \
    -p no:warnings \
    --junitxml="$RUN_XML" \
    2>&1 | tee "$RUN_LOG"
rc=${PIPESTATUS[0]}

# Publish atomically (copy to a temp name in the same dir, then rename), only now that this run
# is complete. The per-run files stay put; last.* is the pointer to this checkout's newest run.
publish_last() {
    local src="$1" dest="$2"
    cp -f -- "$src" "$dest.tmp.$$" && mv -f -- "$dest.tmp.$$" "$dest"
}
if $AFFECTED; then
    echo -e "${YELLOW}$AFFECTED_BANNER${NC}" >&2
    echo "Full output: $RUN_LOG"
    exit "$rc"
fi
publish_last "$RUN_LOG" "$LOG"

# ⚠️ THE EVIDENCE AND ITS PROVENANCE ARE PUBLISHED TOGETHER OR NOT AT ALL.
#
# `last.meta` used to be stamped unconditionally, one line below a `last.xml` that was
# published only `[[ -f "$RUN_XML" ]]`. Any run whose pytest produced no XML — a usage error,
# a collection crash, an OOM'd worker, a `-p` plugin failure — therefore left the PREVIOUS
# run's `last.xml` sitting under a FRESH sha and a fresh epoch. `--require-fresh --summary`
# (scripts/test/test-matrix.sh leg 1.2, which runs no tests at all) then passed, on another run's
# evidence, with provenance that this script had just forged for it. That is exactly the P0
# `--require-fresh` was added to close, reopened from the other end.
#
# On the no-XML path the stale `last.xml` is deliberately LEFT (it is a real artifact of a
# real earlier run, and `--failures` over it is still useful) while its freshness claim is
# DESTROYED, so the only thing that can no longer happen is a fresh-looking pass.
PUBLISHED_XML=false
if [[ -f "$RUN_XML" ]]; then
    publish_last "$RUN_XML" "$XML"
    printf 'sha=%s\nepoch=%s\nrun=%s\n' \
        "$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)" \
        "$(date +%s)" "$RUN_ID" >"$META.tmp.$$" && mv -f -- "$META.tmp.$$" "$META"
    PUBLISHED_XML=true
else
    rm -f "$META"
    echo >&2
    echo -e "${RED}NOT MEASURED: pytest wrote no JUnit XML to $RUN_XML, so this run produced" >&2
    echo -e "  no evidence. Removed $META: a stale $XML must not" >&2
    echo -e "  inherit this run's commit and timestamp. Full output: $RUN_LOG${NC}" >&2
fi

# Keep the newest $KEEP_RUNS runs of THIS checkout; prune only validated files inside its own
# runs/ dir (names are timestamp-prefixed, so a lexical sort is chronological).
prune_old_runs() {
    [[ -n "$RUNS_DIR" && -d "$RUNS_DIR" && "$KEEP_RUNS" =~ ^[0-9]+$ ]] || return 0
    local f stem
    local -a logs=()
    mapfile -t logs < <(find "$RUNS_DIR" -maxdepth 1 -name '*.log' -printf '%f\n' | sort -r)
    for f in "${logs[@]:$KEEP_RUNS}"; do
        stem="${f%.log}"
        [[ "$stem" =~ ^[0-9]{8}T[0-9]{6}-[0-9]+$ ]] || continue
        rm -f -- "$RUNS_DIR/$stem.log" "$RUNS_DIR/$stem.xml"
    done
}
prune_old_runs

# ── Verdict: whose failure is it? ──────────────────────────────────────────
#
# pytest's status alone cannot say. 2 is both "a test module failed to import" (the product's)
# and "the run was cut short"; 5 is "no tests ran"; and every one of 2-5 means something else to
# the scripts that call this one. The JUnit this run wrote is the evidence: a failed or errored
# test in it is the product's failure, anything else non-zero is the harness's.
xml_counts() {
    python3 - "$1" <<'PY'
import sys, xml.etree.ElementTree as ET
try:
    root = ET.parse(sys.argv[1]).getroot()
except (OSError, ET.ParseError):
    print("0 0")
    sys.exit(0)
suites = root.findall(".//testsuite") or [root]
print(sum(int(s.get("tests", 0)) for s in suites),
      sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in suites))
PY
}

HARNESS_REASON=""
pytest_rc=$rc
xml_tests=0
xml_bad=0
if $PUBLISHED_XML; then
    read -r xml_tests xml_bad < <(xml_counts "$XML")
fi
selected_paths=0
for _a in "${ARGS[@]}"; do
    [[ "$_a" != -* && -e "${_a%%::*}" ]] && selected_paths=$((selected_paths + 1))
done
asked="${#ARGS[@]} argument(s), ${selected_paths} path(s) that exist under backend/"
if ((pytest_rc == 0)); then
    if $PUBLISHED_XML && ((xml_tests == 0)); then
        HARNESS_REASON="pytest exited 0 but its JUnit holds no test (${asked})"
    fi
elif ((xml_bad > 0)); then
    rc=1
elif ((pytest_rc > 5)); then
    HARNESS_REASON="pytest ended with status ${pytest_rc}, which is not a pytest exit code (a signal is 128+N), and no test is recorded as failed"
else
    case "$pytest_rc" in
        1) HARNESS_REASON="pytest exited 1 but no test is recorded as failed (a crashed worker or a plugin)" ;;
        2) HARNESS_REASON="pytest was interrupted or could not collect (exit 2) and no test is recorded as failed" ;;
        3) HARNESS_REASON="pytest internal error (exit 3)" ;;
        4) HARNESS_REASON="pytest usage error (exit 4): check the arguments; paths are relative to backend/ (${asked})" ;;
        5) HARNESS_REASON="no tests ran (pytest exit 5): the selection collected nothing (${asked})" ;;
    esac
fi
if [[ -n "$HARNESS_REASON" ]]; then
    ((pytest_rc > 5)) || rc=$EXIT_HARNESS
fi

echo
# Never summarise from an artifact this run did not produce — a tally that belongs to the
# previous run is the "green result you cannot attribute" this whole script exists to prevent.
if $PUBLISHED_XML; then
    report_summary
fi
echo
if [[ $rc -ne 0 ]]; then
    # Same rule as the summary above: an XML this run did not write describes someone else's
    # failures, and listing them under a fresh run's exit code is worse than listing none.
    $PUBLISHED_XML && report_failures
    echo
    [[ -z "$HARNESS_REASON" ]] ||
        echo -e "${RED}HARNESS FAILED: ${HARNESS_REASON}. Not a verdict on the code (exit ${rc}).${NC}" >&2
    echo -e "${RED}Full output: $RUN_LOG${NC}"
    echo -e "${YELLOW}Re-report without re-running: $0 --failures${NC}"
else
    echo -e "${GREEN}Full output: $RUN_LOG  (re-report with $0 --summary)${NC}"
fi
exit "$rc"
