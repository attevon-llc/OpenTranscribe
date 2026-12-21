#!/bin/bash
# OpenTranscribe — E2E test runner (issue #123)
#
# Runs the Playwright browser suite against the live dev stack.
# E2E is LOCAL-ONLY by design (no GitHub Actions job) — see issue #123.
#
# Usage:
#   ./scripts/test/e2e/run-e2e.sh                     # full e2e suite, headless
#   ./scripts/test/e2e/run-e2e.sh -m upload           # one marker (upload/search/...)
#   ./scripts/test/e2e/run-e2e.sh --headed            # visible browser (DISPLAY=:11)
#   ./scripts/test/e2e/run-e2e.sh tests/e2e/test_search.py -v   # pytest passthrough
#   ./scripts/test/e2e/run-e2e.sh --fresh myname      # target the isolated `otfresh-myname` deployment
#   ./scripts/test/e2e/run-e2e.sh --artifacts DIR     # keep junit XML, traces and run.log under DIR/e2e
#                                                # (OT_ARTIFACTS_DIR; scripts/lib/artifacts-dir.sh)
#
# Sharded runs (scripts/release/60-test.sh with OT_TEST_SHARDS>1; each shard is its own stack), by env
# because run-dev-tests.sh calls this script with no arguments:
#   E2E_PHASES="phase1 chat visual"  the phases this run owns (default all three); a phase left out
#                                    runs on another shard and is neither run nor counted here
#   E2E_SPLIT=<group>/<splits>       run only pytest-split group <group> of phase 1, and write the
#                                    node ids of the group and of the unsplit phase 1
#                                    (e2e-phase1.manifest, e2e-phase1.full.manifest) for
#                                    scripts/guards/check_shard_coverage.py
#   E2E_DURATIONS_PATH=<json>        pytest-split durations (missing: an even split by test count)
#
# A bare `--fresh` stack has no overlays (mock LLM, identity providers, watch), so the overlay-gated
# tests skip and the phases report NOT MEASURED. To measure a throwaway stack, run it through
# scripts/test/run-dev-tests.sh (`--e2e-only --fresh NAME --all-overlays`), which starts the overlays.
#
# The target is resolved by scripts/lib/stack_target.py from the compose project's OBSERVED
# ports (issue #965), then checked (healthy, code=bind, the fonts asset) before any phase; a
# failure exits with its stack-target code (20-28, scripts/CLAUDE.md). With no flag it targets
# COMPOSE_PROJECT_NAME or the one live project; E2E_FRONTEND_URL + E2E_BACKEND_URL name a
# stack by hand (the project is whatever publishes the backend port). The resolver also
# exports POSTGRES_PORT/OPENSEARCH_PORT/MINIO_PORT/REDIS_PORT for the fixtures that talk to
# those services directly, so they follow the same project.

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
VENV_PY="$PROJECT_ROOT/backend/venv/bin/python"

# --fresh <name>: derive E2E_FRONTEND_URL/E2E_BACKEND_URL from the port offset recorded
# for an isolated `--fresh --port-offset` deployment (issue #965). Parsed out of the
# argument list FIRST, before the generic ARGS handling below, since `--fresh <name>`
# is not a pytest path/marker and must never reach pytest as one.
# shellcheck source=scripts/lib/artifacts-dir.sh
source "$PROJECT_ROOT/scripts/lib/artifacts-dir.sh"
FRESH_NAME=""
_RUN_E2E_FILTERED_ARGS=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --fresh)
            if [[ $# -lt 2 || -z "${2:-}" ]]; then
                echo -e "${RED}--fresh requires a deployment name, e.g. --fresh myname${NC}" >&2
                exit 1
            fi
            FRESH_NAME="$2"
            shift 2
            ;;
        --artifacts)
            if [[ $# -lt 2 || -z "${2:-}" ]]; then
                echo -e "${RED}--artifacts requires a directory${NC}" >&2
                exit 1
            fi
            artifacts_set_root "$2"
            shift 2
            ;;
        *)
            _RUN_E2E_FILTERED_ARGS+=("$1")
            shift
            ;;
    esac
done
set -- "${_RUN_E2E_FILTERED_ARGS[@]}"
artifacts_tee_log e2e

# Pure bash URL host/port extraction (no python dependency for this early check).
# Assumes the simple `scheme://host[:port]` shape every URL this script deals with has.
url_host() {
    local rest="${1#*://}"
    local hostport="${rest%%/*}"
    echo "${hostport%%:*}"
}
url_port() {
    local rest="${1#*://}"
    local hostport="${rest%%/*}"
    if [[ "$hostport" == *:* ]]; then
        echo "${hostport##*:}"
    else
        echo "$2"
    fi
}

# The target stack comes from the shared resolver (scripts/lib/stack_target.py), never from
# port arithmetic: it reads the OBSERVED published ports of one compose project, so a missing
# `.fresh/<name>.offset` can no longer silently mean "offset 0 = the live stack" (plan P3,
# issue #965's mixed-stack failure). It exports COMPOSE_PROJECT_NAME, every *_PORT the stack
# publishes (POSTGRES/OPENSEARCH/MINIO/REDIS/BACKEND, the IdP and mock-LLM ports),
# OT_RESOLVED_MOCK_*_PORT and E2E_FRONTEND_URL/E2E_BACKEND_URL, and refuses (exit 21) when an
# already-exported port belongs to a different project.
# shellcheck source=scripts/lib/stack-target.sh
source "$PROJECT_ROOT/scripts/lib/stack-target.sh"
EXPLICIT_FRONTEND_URL="${E2E_FRONTEND_URL:-}"
EXPLICIT_BACKEND_URL="${E2E_BACKEND_URL:-}"
st_rc=0
if [[ -n "$FRESH_NAME" ]]; then
    st_target --fresh "$FRESH_NAME" || st_rc=$?
elif [[ -n "$EXPLICIT_BACKEND_URL" ]]; then
    # URLs given by hand: the project is whatever publishes the backend's port.
    _backend_owner="$(python3 "$PROJECT_ROOT/scripts/lib/stack_target.py" resolve \
        --port-owner "$(url_port "$EXPLICIT_BACKEND_URL" 80)")" || _backend_owner=""
    if [[ -z "$_backend_owner" ]]; then
        echo -e "${RED}stack-target: no compose project publishes ${EXPLICIT_BACKEND_URL}." \
            "Start the stack (./opentr.sh start dev) or pass --fresh <name>.${NC}" >&2
        exit 20
    fi
    st_target --project "$_backend_owner" || st_rc=$?
else
    st_target || st_rc=$?
fi
if [[ "$st_rc" -ne 0 ]]; then
    echo -e "${RED}E2E target stack could not be resolved safely (stack-target exit ${st_rc}).${NC}" >&2
    exit "$st_rc"
fi
# Hand-given URLs win over the observed ones, but only after the ownership cross-check below.
[[ -z "$EXPLICIT_FRONTEND_URL" ]] || E2E_FRONTEND_URL="$EXPLICIT_FRONTEND_URL"
[[ -z "$EXPLICIT_BACKEND_URL" ]] || E2E_BACKEND_URL="$EXPLICIT_BACKEND_URL"
: "${E2E_FRONTEND_URL:?stack-target resolved no frontend port for project $ST_PROJECT}"
: "${E2E_BACKEND_URL:?stack-target resolved no backend port for project $ST_PROJECT}"
export E2E_FRONTEND_URL E2E_BACKEND_URL

# The test IdP overlays are isolated and offset too (issue #347), so the auth fixtures follow
# the ports the resolver observed; without an overlay running they keep their own defaults.
[[ -z "${KEYCLOAK_PORT:-}" ]] || export KEYCLOAK_URL="${KEYCLOAK_URL:-http://localhost:${KEYCLOAK_PORT}}"
[[ -z "${LDAP_TEST_UI_PORT:-}" ]] || export LLDAP_URL="${LLDAP_URL:-http://localhost:${LDAP_TEST_UI_PORT}}"
[[ -z "${LDAP_TEST_PORT:-}" ]] || export LLDAP_LDAP_PORT="${LLDAP_LDAP_PORT:-${LDAP_TEST_PORT}}"

# Frontend and backend must be the SAME project: a hand-given pair can name two stacks.
for _url in "$E2E_FRONTEND_URL" "$E2E_BACKEND_URL"; do
    _owner="$(python3 "$PROJECT_ROOT/scripts/lib/stack_target.py" resolve \
        --port-owner "$(url_port "$_url" 80)")" || _owner=""
    if [[ "$_owner" != "$ST_PROJECT" ]]; then
        echo -e "${RED}stack-target: ${_url} is published by '${_owner:-nothing}', not by the" \
            "target project '${ST_PROJECT}' (a mixed-stack run, issue #965).${NC}" >&2
        exit 21
    fi
done

# `healthy` and the gitignored fonts (a WORKTREE-only asset: the visual and a11y captures
# refuse to run without Poppins) are checked once here, before any phase. `code=bind` proves a
# dev stack serves THIS checkout; set E2E_REQUIRE_CODE=any for an image-based stack (it then
# accepts a bind OR an image whose sha is HEAD). ST_ALLOW='<check>=<reason>' overrides, recorded.
st_rc=0
st_require healthy asset:frontend-fonts "code=${E2E_REQUIRE_CODE:-bind}" || st_rc=$?
if [[ "$st_rc" -ne 0 ]]; then
    exit "$st_rc"
fi

# A browser run refuses while another project is starting containers (scripts/lib/host-churn-guard.sh).
# shellcheck source=scripts/lib/host-churn-guard.sh
source "$PROJECT_ROOT/scripts/lib/host-churn-guard.sh"
refuse_on_host_churn "$ST_PROJECT"

FRONTEND_HOST="$(url_host "$E2E_FRONTEND_URL")"
FRONTEND_PORT="$(url_port "$E2E_FRONTEND_URL" 80)"
BACKEND_HOST="$(url_host "$E2E_BACKEND_URL")"
BACKEND_PORT="$(url_port "$E2E_BACKEND_URL" 80)"

# Logged unconditionally (issue #965) — a result must always be attributable to the
# stack that produced it. The mixed-stack guard itself lives in conftest.py's
# `pytest_configure` (stack_urls.mixed_stack_problem), which runs before any
# test and pytest.exit(3)s loudly on a mismatch rather than letting the run continue
# against two different stacks.
echo -e "${GREEN}E2E target stack:${NC} frontend=${E2E_FRONTEND_URL} backend=${E2E_BACKEND_URL}"

# A phase that declined to be counted is neither a pass nor a failure. 4 is the same code
# scripts/test/run-integration-tests.sh uses for it, and the same one scripts/test/run-dev-tests.sh's
# run_phase already translates into a `NOT MEASURED` row (and its own exit 5). Reusing it
# means the e2e phase needs no special case there.
EXIT_NOT_MEASURED=4
# pytest ends 1 when a test failed and 2-4 when it did not run to a verdict (interrupted, internal
# error, usage error). The second kind is the harness failing: 70, sysexits EX_SOFTWARE, as in
# scripts/test/run-backend-tests.sh. run-dev-tests.sh renders it as HARNESS FAILED.
EXIT_HARNESS=70

# Where per-phase junit XML lands, so a skip can be attributed after the fact and
# scripts/test/analyze-test-timing.py has something to read. Same convention (and same
# override shape) as run-integration-tests.sh's GATE_ARTIFACT_DIR, so run-dev-tests.sh can
# point it at its own per-run report dir.
E2E_ARTIFACT_DIR="${E2E_ARTIFACT_DIR:-$(artifacts_dir e2e "${REPORT_DIR:-/tmp/ot-e2e-gate}")}"
mkdir -p "$E2E_ARTIFACT_DIR"
# Each phase gets its OWN Playwright --output (playwright-<phase>/ under the dir above).
# ⚠️ A plugin option's path value travels in ONE token (`--output=<dir>`, `--durations-path=<f>`).
# pytest picks its rootdir and ini file before plugins load, from every free argument that names
# an existing path, and a plugin's option is not known yet then: `--output <dir>` makes <dir> such
# an argument. Once the dir (or a stored durations file) existed under the repo root, the root
# pyproject.toml became the config and every e2e-only marker a collection error (D-055,
# backend/tests/unit/tooling/test_shard_split_keeps_suite_config.py).
# pytest-playwright deletes its output directory when a session starts, so with the shared
# default `test-results/` the chat and visual phases wiped every trace and screenshot phase 1
# had just kept for its failures, and a timeout there left nothing to read.

# ⚠️ `-rs` and `--junitxml` on EVERY pytest phase below, deliberately — the rule
# run-integration-tests.sh already applies to the backend gate.
#
# Measured drift across three runs of THIS suite, same tree, same day, with nothing
# recording it anywhere (phase 1 | chat | visual):
#   2026-09-06 19:58  standalone   323 passed 41 skipped | 11 passed 24 skipped | 2 passed 8 skipped
#   2026-09-06 20:50  --full       333 passed 24 skipped | 11 passed 24 skipped | 2 passed 8 skipped
#   2026-09-07 01:31  --full       314 passed 25 skipped | 29 passed  3 skipped | 4 passed 6 skipped
#   2026-09-07 11:43  --full       340 passed 23 skipped | 31 passed  2 skipped | 2 passed 6 skipped
# 21 chat tests silently stopped running between the second and third runs and the phase
# still reported PASS both times. `grep SKIPPED` on any of those logs returns nothing,
# because no phase ran with `-rs`. Both flags cost nothing at runtime.
SKIP_REASONS=(-rs)

#: Per-phase skip ceilings: over the ceiling, an exit-0 phase is NOT MEASURED, never PASS.
#: Same reasoning as run-integration-tests.sh's INTEGRATION_SKIP_CEILING/GPU_SKIP_CEILING —
#: exit 0 with mass skips is indistinguishable from a real pass.
#:
#: ⚠️ These are TODAY'S REALITY, not the target. A ceiling is a FLOOR TO DRIVE DOWN — never
#: raise one to make a phase green, and re-derive it whenever anything changes what the suite
#: owns. 25/3/6 were set before the data-ownership work removed skips, and this comment
#: already said that leaving them stale is itself a failure.
#:
#: RE-DERIVED 2026-09-07 from the junit artifacts of the run that had just completed
#: (`/tmp/ot-run-dev-tests.mYICD5/e2e-xml/*.xml`, 11:43-11:49), not from the terminal log —
#: mock-llm/keycloak overlays up, NO --with-pki, NO --with-watch, no RUN_PIPELINE_SMOKE, no
#: RUN_SEARCH_QUALITY_TESTS. Re-derive with:
#:   python3 -c "import xml.etree.ElementTree as E,sys;r=E.parse(sys.argv[1]).getroot();
#:               print(sum(int(t.get('skipped')) for t in r.iter('testsuite')))" <phase>.xml
#:
#: ⚠️ That run had TWO FAILURES IN EVERY PHASE (phase 1: two OIDC login tests; chat: two
#: test_chat tests; visual: the chat_trace light/dark pair), so these are measured
#: under-failure, not a clean-run baseline: a fixture that errors takes its dependants' skips
#: with it, in either direction. Re-derive again after the first fully green run.
#:
#: Phase 1 — 365 tests, 23 skipped, each attributed by `-rs`:
#:   10  PKI            — 7 "requires RUN_PKI_E2E=true and PKI overlay running" + 3 "PKI is
#:                        not enabled" (test_pki.py, test_auth_buttons.py::TestPKIButton)
#:    4  MFA            — one "User cannot set up MFA", the rest of the chain then skips on
#:                        "MFA not configured for test user — run setup test first"
#:    3  pipeline smoke — RUN_PIPELINE_SMOKE=1, strict opt-in (--with-pipeline-smoke)
#:    2  search corpus  — needs the self-seeded RUN_SEARCH_QUALITY_TESTS corpus
#:    2  watch sources  — stack started without --with-watch (the stepper walk and the local
#:                        source create; `--all-overlays` starts the overlay on the `test` leg, so
#:                        there they run. The S3 import test, test_watch_sources_import_e2e.py,
#:                        needs no overlay and never skips: it fails on any real error.)
#:    1  MFA (setup)    — "MFA not required for this user — run setup test first"
#:    1  search pager   — 'administration' matches <2 pages in this dev corpus
#: Phase 2 (chat) — 35 tests, 2 skipped: "LLM is configured — the setup CTA path does not
#:   apply" and "Settings modal could not be opened programmatically in this build". The 24
#:   this file used to record were the whole family gated off by the mock-llm container the
#:   unit suite was killing (fixed on this branch), so even 3 was already history.
#: Phase 3 (visual) — the 4 seeded-corpus surfaces (gallery / file_detail / speakers / search,
#:   light+dark = 8 tests) are DESELECTED by the `visual_corpus` marker, not skipped: they only
#:   exist on the stack `scripts/test/e2e/update-visual-baselines.sh` builds, and
#:   `update-visual-baselines.sh --check` measures them there (CHANGED/identical table, exit 5 on
#:   a change). The other surfaces run on this stack and must not skip.
#:
#: Owner of the residue that is NOT deployment shape (PKI / watch / opt-in gates): the hardening
#: inventory rows KR-S047 and KR-S050 (docs/design/repo-hardening/inventory/known-red.tsv). It is
#: the dev-data-dependent tail — the 3 visual pairs, the search pager, the search corpus. Lower
#: these ceilings in the same commit that removes a skip, or this file records a target nobody
#: moved.
E2E_SKIP_CEILING="${E2E_SKIP_CEILING:-23}"              # 23 measured with overlays up; 41 with none
E2E_CHAT_SKIP_CEILING="${E2E_CHAT_SKIP_CEILING:-2}"     # 2 with the mock LLM up; 24 = the whole family gated off
E2E_VISUAL_SKIP_CEILING="${E2E_VISUAL_SKIP_CEILING:-0}" # corpus surfaces are deselected, so nothing here may skip

# shellcheck source=scripts/lib/port.sh
source "$SCRIPT_DIR/../../lib/port.sh"

if [ ! -x "$VENV_PY" ]; then
    echo -e "${RED}backend/venv not found — create it per CLAUDE.md first.${NC}"
    exit 1
fi
if ! port_open "$FRONTEND_PORT" "$FRONTEND_HOST" || ! port_open "$BACKEND_PORT" "$BACKEND_HOST"; then
    echo -e "${RED}Frontend (${E2E_FRONTEND_URL}) / backend (${E2E_BACKEND_URL}) not reachable.${NC}"
    echo -e "Start the stack with: ${YELLOW}./opentr.sh start dev${NC}" \
        "(or point --fresh <name> / E2E_FRONTEND_URL+E2E_BACKEND_URL at an isolated stack)"
    exit 1
fi

# Signature-scoped sweep of orphaned test data (issue #629) — registers this run as a
# live testrun marker first (protecting anything IT creates from a concurrently
# starting sweep), then clears Tier A leftovers from any PREVIOUS killed run. A sweep
# failure must never block the e2e run itself, so it is guarded the same way the pytest
# phases further down are (`|| sweep_rc=$?` + a printed warning), not with `set +e`.
# The same Tier A sweep runs again at the END from an EXIT trap (issue #1195), so this
# run's own leftovers are cleared even when a phase fails or the run is interrupted; it
# never changes the exit code.
source "$PROJECT_ROOT/scripts/test/testrun-registry.sh"
testrun_begin
# shellcheck source=scripts/lib/test-data-sweep.sh
source "$PROJECT_ROOT/scripts/lib/test-data-sweep.sh"
tds_sweep_at_exit "$VENV_PY" "$PROJECT_ROOT"
if [ "${OT_SKIP_TEST_DATA_SWEEP:-}" = "1" ]; then
    echo -e "${YELLOW}Test-data sweep: skipped (OT_SKIP_TEST_DATA_SWEEP=1)${NC}"
else
    sweep_rc=0
    "$VENV_PY" "$PROJECT_ROOT/scripts/dev/cleanup-test-data.py" --execute-unambiguous || sweep_rc=$?
    if [ "$sweep_rc" -ne 0 ]; then
        echo -e "${YELLOW}Test-data sweep exited $sweep_rc — continuing with the e2e run anyway${NC}"
    fi
fi

cd "$PROJECT_ROOT"

# The usage header documents `tests/e2e/test_x.py` (relative to backend/), but pytest runs from
# the repo root, where that path is outside the backend rootdir/conftest: the run then dies on
# "unrecognized arguments: --backend-url". Map such an argument onto backend/, keeping any
# `::node` suffix. Flags and already-correct paths pass through untouched.
normalize_e2e_paths() {
    local a
    for a in "$@"; do
        case "$a" in
            tests/e2e*) printf '%s\n' "backend/$a" ;;
            *) printf '%s\n' "$a" ;;
        esac
    done
}
mapfile -t ARGS < <(normalize_e2e_paths "$@")
# Default to the whole e2e directory when no path argument was given.
# NOTE: never use "${ARGS[@]:-}" — on an empty array it expands to ONE EMPTY
# STRING argument, which pytest treats as "collect the repo root".
#
# WHOLE_TREE records whether we are scanning every e2e file or a caller-selected
# subset. It decides how "0 tests collected" is read below — see resolve_phase.
WHOLE_TREE=true
if [[ ${#ARGS[@]} -eq 0 ]]; then
    ARGS=("backend/tests/e2e/")
else
    HAS_PATH=false
    for a in "${ARGS[@]}"; do
        case "$a" in backend/tests/e2e* | tests/e2e*) HAS_PATH=true ;; esac
    done
    if $HAS_PATH; then
        WHOLE_TREE=false
    else
        ARGS=("backend/tests/e2e/" "${ARGS[@]}")
    fi
fi

# Skipped-test count for one phase, read from its junit XML rather than grepped out of the
# terminal output. The XML is the record that survives the run, and "could not count" must
# never read as zero — an unreadable/absent report exits non-zero here and the caller treats
# that as NOT MEASURED rather than as a clean phase.
phase_skipped() {
    "$VENV_PY" - "$1" <<'PYEOF'
import sys
import xml.etree.ElementTree as ET

try:
    root = ET.parse(sys.argv[1]).getroot()
except Exception as exc:  # absent, empty, or truncated by a crashed worker
    print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
    sys.exit(1)
suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
print(sum(int(s.get("skipped", 0)) for s in suites))
PYEOF
}

# Parallelize across files by default (loadfile keeps each file's tests
# serial on one worker, preserving module-scoped fixtures and intra-file
# ordering). Visual-regression tests are screenshot comparisons and need a
# QUIET stack — they run serially in a second phase. E2E_WORKERS=0 disables
# parallelism entirely; an explicit -n or -m in the args wins.
HAS_CUSTOM=false
for a in "${ARGS[@]}"; do
    case "$a" in -n | -n* | --numprocesses* | -m) HAS_CUSTOM=true ;; esac
done
# The dev stack's engine has one playback slot per worker (deploy/compose/dev/docker-compose.dev.yml,
# OT_ENGINE_PLAYBACK_MAX_SESSIONS, default 3): raise both together.
WORKERS="${E2E_WORKERS:-3}"

if $HAS_CUSTOM || [[ "$WORKERS" == "0" ]]; then
    echo -e "${GREEN}Running E2E:${NC} pytest ${ARGS[*]}"
    # Our flags go FIRST so a caller passing its own --junitxml (or -p no:cacheprovider,
    # or anything else) still wins: pytest takes the last occurrence. No ceiling is applied
    # to this path — the caller chose the selection, so its legitimate skip count is theirs
    # to know, not this script's.
    #
    # ⚠️ NOT `exec`. pytest's own exit 4 means "usage error" — and 4 is THIS script's
    # NOT MEASURED code, which run-dev-tests.sh renders as a phase that declined to be
    # counted. `exec`ing pytest handed its raw code straight to the caller, so a mistyped
    # flag on this path reported as "verified nothing" rather than as a failure: the
    # green-ish reading of a broken invocation. The three-phase path below already maps
    # pytest's codes through resolve_phase; this one could not, because exec left no process
    # to map them. pytest's other codes keep their meaning and propagate unchanged.
    custom_rc=0
    "$VENV_PY" -m pytest "${SKIP_REASONS[@]}" \
        --base-url "$E2E_FRONTEND_URL" --backend-url "$E2E_BACKEND_URL" \
        --output="$E2E_ARTIFACT_DIR/playwright-custom" \
        --junitxml="$E2E_ARTIFACT_DIR/e2e-custom.xml" "${ARGS[@]}" || custom_rc=$?
    if [[ $custom_rc -eq $EXIT_NOT_MEASURED ]]; then
        echo -e "${RED}pytest exited ${custom_rc} — a USAGE ERROR, not a measurement." \
            "Reporting it as a failure so it cannot be read as NOT MEASURED.${NC}" >&2
        exit 1
    fi
    exit "$custom_rc"
fi

# Warm the Vite dev server first: after frontend edits the first browser
# visit triggers on-demand module re-transforms that can stall page loads
# past test timeouts. One throwaway headless visit compiles everything.
"$VENV_PY" - <<'PYEOF' || true
import os
from playwright.sync_api import sync_playwright
base_url = os.environ.get("E2E_FRONTEND_URL", "http://localhost:5173")
with sync_playwright() as p:
    b = p.chromium.launch()
    page = b.new_page()
    for path in ("/", "/login"):
        try:
            page.goto(f"{base_url}{path}", timeout=60000)
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
    b.close()
PYEOF

# pytest exit 5 means "no tests collected", which is NOT a test failure. Both phases below
# are marker-filtered, so a caller-selected subset can legitimately contain nothing for one
# of them: run-e2e-smoke.sh passes four files that hold no `visual` test, phase 2 collected
# 0, exited 5, and the smoke script therefore ALWAYS exited non-zero. Nobody noticed because
# the pre-merge gate's --e2e-smoke calls pytest directly rather than going through here.
#
# The narrow reading matters. Only 5 is forgiven, and only for a subset:
#   * 1/2/3/4 (failures, interrupt, internal error, usage error) always propagate, so a real
#     phase-2 failure still fails the run;
#   * on the WHOLE tree, 0 collected means the MARKER selects nothing — a renamed or dropped
#     `visual` marker would silently delete the entire screenshot suite from the gate, which
#     is exactly the class of bug --strict-markers exists to prevent. That stays a failure.
resolve_phase() {
    local code=$1 phase=$2
    if [[ $code -ne 5 ]]; then
        echo "$code"
        return
    fi
    if $WHOLE_TREE; then
        echo -e "${RED}${phase}: 0 tests collected from the whole e2e tree.${NC}" >&2
        echo -e "${RED}  The marker selects nothing — treat this as a broken selector.${NC}" >&2
        echo "$code"
    else
        echo -e "${YELLOW}${phase}: no matching tests in the selected files — phase skipped.${NC}" >&2
        echo 0
    fi
}

# The failure exit from the three phase statuses: 0 if none failed, 1 if any phase has a failed test
# (pytest 1), else EXIT_HARNESS (a phase ended 2-4 or above 5 without a verdict).
e2e_failure_code() {
    local code=0 st
    for st in "$@"; do
        case "$st" in
            0) ;;
            1)
                echo 1; return
                ;;
            *) code=$EXIT_HARNESS ;;
        esac
    done
    echo "$code"
}

# Records a phase as NOT MEASURED when it PASSED but skipped past its ceiling.
#
# Only for the WHOLE tree: a caller-selected subset legitimately holds a different, unknown
# number of environment-gated tests, and applying the full suite's ceiling to
# `run-e2e-smoke.sh`'s four files (or run-dev-tests.sh's single pipeline-smoke file) would
# report NOT MEASURED for a selection that measured exactly what it was asked to.
NOT_MEASURED_PHASES=()
enforce_skip_ceiling() {
    local phase=$1 rc=$2 xml=$3 ceiling=$4
    $WHOLE_TREE || return 0
    [[ $rc -eq 0 ]] || return 0 # a real failure outranks "unmeasured", as in the backend gate

    local skipped
    if ! skipped=$(phase_skipped "$xml" 2>/dev/null); then
        echo -e "${YELLOW}⊘ ${phase} NOT MEASURED — could not read $xml${NC}" >&2
        NOT_MEASURED_PHASES+=("$phase (no readable junit report)")
        return 0
    fi
    if [[ "$skipped" -gt "$ceiling" ]]; then
        echo -e "${YELLOW}⊘ ${phase} NOT MEASURED — ${skipped} test(s) skipped, ceiling is ${ceiling}${NC}" >&2
        echo -e "  Exit 0 with mass skips is indistinguishable from a real pass. Something the" >&2
        echo -e "  suite needs is unreachable, or a gate has started skipping silently." >&2
        echo -e "  Every phase runs with -rs: grep this run's output for 'SKIPPED' to see why," >&2
        echo -e "  or read $xml." >&2
        if [[ -z "${OT_DEV_TESTS_RUN:-}" ]]; then
            echo -e "  Overlay skips (mock LLM, identity providers, watch) mean this stack was started" >&2
            echo -e "  without them: scripts/test/run-dev-tests.sh --e2e-only --all-overlays [--fresh NAME]" >&2
            echo -e "  starts them on the stack it tests." >&2
        fi
        NOT_MEASURED_PHASES+=("$phase ($skipped skipped > $ceiling)")
    else
        echo -e "${GREEN}${phase}: ${skipped} skipped (ceiling ${ceiling})${NC}"
    fi
    return 0
}

# e2e_phase_on <phase>: whether this run owns the phase (E2E_PHASES, default phase1 chat visual;
# `watch` is opt-in: phase 1 already runs both watch files on the whole tree, this phase runs
# just them, for `E2E_PHASES=watch` and the manual scripts/test/test-watch-e2e.sh path).
e2e_phase_on() {
    [[ " ${E2E_PHASES:-phase1 chat visual} " == *" $1 "* ]]
}
# A misspelt phase would silently run nothing: only the three names, at least one of them.
read -r -a _e2e_phases <<<"${E2E_PHASES:-phase1 chat visual}"
_e2e_bad=$((${#_e2e_phases[@]} == 0))
for _p in "${_e2e_phases[@]}"; do
    case "$_p" in phase1 | chat | visual | watch) ;; *) _e2e_bad=1 ;; esac
done
if ((_e2e_bad)); then
    echo -e "${RED}E2E_PHASES may name only phase1, chat, visual and watch (got '${E2E_PHASES:-}')${NC}" >&2
    exit 2
fi

# Phase 1 split (E2E_SPLIT, header). duration_based_chunks, not least_duration: it cuts the
# collection order into contiguous ranges, so a file stays on one shard except at a cut, and the
# e2e files whose later tests need an earlier one (the MFA chain) are not scattered. A test that
# skips because its chain was cut raises the skip total, which 60-test.sh checks against this
# phase's ceiling over all shards together: never a silent pass.
PHASE1_SPLIT=()
if [[ -n "${E2E_SPLIT:-}" ]]; then
    if [[ ! "$E2E_SPLIT" =~ ^([1-9][0-9]*)/([1-9][0-9]*)$ ]] || ((BASH_REMATCH[1] > BASH_REMATCH[2])); then
        echo -e "${RED}E2E_SPLIT must be <group>/<splits>, got '${E2E_SPLIT}'${NC}" >&2
        exit 2
    fi
    PHASE1_SPLIT=(-p tests.shard_manifest --splits "${BASH_REMATCH[2]}" --group "${BASH_REMATCH[1]}"
        --splitting-algorithm duration_based_chunks
        "--durations-path=${E2E_DURATIONS_PATH:-$E2E_ARTIFACT_DIR/no-durations.json}")
    if [[ "${OT_TEST_STORE_DURATIONS:-}" == 1 ]]; then
        # pytest-split opens the path for writing at session finish and creates no directory.
        mkdir -p -- "$(dirname -- "${E2E_DURATIONS_PATH:-$E2E_ARTIFACT_DIR/no-durations.json}")"
        PHASE1_SPLIT+=(--store-durations)
    fi
    # The shard manifest plugin is backend/tests/shard_manifest.py; this suite runs from the repo root.
    export PYTHONPATH="$PROJECT_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"
    # The reference: the same phase-1 selection, unsplit, collected only (its `-m` comes before the
    # paths so test_release_e2e_selection.py counts three phases; a drifted copy is a manifest
    # mismatch that fails the shard coverage check, and test_release_test_shard_runners.py pins it).
    if ! OT_SHARD_MANIFEST="$E2E_ARTIFACT_DIR/e2e-phase1.full.manifest" \
        "$VENV_PY" -m pytest --base-url "$E2E_FRONTEND_URL" --backend-url "$E2E_BACKEND_URL" \
        --output="$E2E_ARTIFACT_DIR/playwright-phase1-collect" \
        -m "not visual and not chat and not support_access and not first_run" "${ARGS[@]}" \
        -p tests.shard_manifest --collect-only -q \
        "${SKIP_REASONS[@]}" --junitxml="$E2E_ARTIFACT_DIR/e2e-phase1-collect.xml" >/dev/null; then
        echo -e "${RED}HARNESS FAILED: could not collect the unsplit phase 1 for the shard manifest${NC}" >&2
        exit "$EXIT_HARNESS"
    fi
    export OT_SHARD_MANIFEST="$E2E_ARTIFACT_DIR/e2e-phase1.manifest"
fi

status=0
if e2e_phase_on phase1; then
    echo -e "${GREEN}Running E2E (parallel, ${WORKERS} workers, visual+chat excluded):${NC} pytest ${ARGS[*]} ${PHASE1_SPLIT[*]}"
    "$VENV_PY" -m pytest --base-url "$E2E_FRONTEND_URL" --backend-url "$E2E_BACKEND_URL" \
        --output="$E2E_ARTIFACT_DIR/playwright-phase1" \
        "${ARGS[@]}" -m "not visual and not chat and not support_access and not first_run" -n "$WORKERS" --dist loadfile \
        "${SKIP_REASONS[@]}" --junitxml="$E2E_ARTIFACT_DIR/e2e-phase1.xml" ${PHASE1_SPLIT[@]+"${PHASE1_SPLIT[@]}"} || status=$?
    unset OT_SHARD_MANIFEST
    status=$(resolve_phase "$status" "Phase 1 (-m 'not visual and not chat and not support_access and not first_run')")
    enforce_skip_ceiling "Phase 1 (-m 'not visual and not chat and not support_access and not first_run')" "$status" \
        "$E2E_ARTIFACT_DIR/e2e-phase1.xml" "$E2E_SKIP_CEILING"
fi

# The chat family's RAG turns run serially: each is a full turn (retrieval +
# rerank + LLM stream) against the one shared stack, and measured under
# 3 parallel workers the stack occasionally pushed a turn past the 90s
# stream watchdog, failing a RANDOM chat test each run. They are the
# `chat-turns` xdist group (one worker). Beside them runs the `chat-ingest`
# group, test_chat_deleted_source.py, which spends its time waiting for the
# transcription of files it uploads itself (257 of 509 s, W0 run 5). Every
# chat test is in one group: backend/tests/unit/tooling/test_e2e_chat_lanes.py.
chat_status=0
if e2e_phase_on chat; then
    echo -e "${GREEN}Running E2E (chat, two lanes: turns serial, ingest beside them):${NC}"
    "$VENV_PY" -m pytest --base-url "$E2E_FRONTEND_URL" --backend-url "$E2E_BACKEND_URL" \
        --output="$E2E_ARTIFACT_DIR/playwright-chat" \
        "${ARGS[@]}" -m chat -n 2 --dist loadgroup \
        "${SKIP_REASONS[@]}" --junitxml="$E2E_ARTIFACT_DIR/e2e-chat.xml" || chat_status=$?
    chat_status=$(resolve_phase "$chat_status" "Phase 2 (-m chat)")
    enforce_skip_ceiling "Phase 2 (-m chat)" "$chat_status" \
        "$E2E_ARTIFACT_DIR/e2e-chat.xml" "$E2E_CHAT_SKIP_CEILING"
fi

visual_status=0
if e2e_phase_on visual; then
    echo -e "${GREEN}Running E2E (visual regression, serial):${NC}"
    "$VENV_PY" -m pytest --base-url "$E2E_FRONTEND_URL" --backend-url "$E2E_BACKEND_URL" \
        --output="$E2E_ARTIFACT_DIR/playwright-visual" \
        "${ARGS[@]}" -m "visual and not visual_corpus" \
        "${SKIP_REASONS[@]}" --junitxml="$E2E_ARTIFACT_DIR/e2e-visual.xml" || visual_status=$?
    visual_status=$(resolve_phase "$visual_status" "Phase 3 (-m visual, corpus surfaces deselected)")
    enforce_skip_ceiling "Phase 3 (-m visual, corpus surfaces deselected)" "$visual_status" \
        "$E2E_ARTIFACT_DIR/e2e-visual.xml" "$E2E_VISUAL_SKIP_CEILING"
fi

# Watch phase: both watch files, and only when the stack was started with --with-watch. Without it
# the phase is NOT RUN with the reason (exit 5 via NOT_MEASURED_PHASES), never a silent skip. The
# probe is a GET of /api/watch-sources/capabilities; a probe that errors is a harness failure.
watch_status=0
if e2e_phase_on watch; then
    watch_reason="$("$VENV_PY" - "$E2E_BACKEND_URL" <<'PYEOF'
import os, sys
import requests
backend = sys.argv[1]
try:
    tok = requests.post(
        f"{backend}/api/auth/token",
        data={"username": os.environ.get("E2E_ADMIN_EMAIL", "admin@example.com"),
              "password": os.environ.get("E2E_ADMIN_PASSWORD", "password")},
        timeout=30,
    )
    tok.raise_for_status()
    caps = requests.get(f"{backend}/api/watch-sources/capabilities",
                        headers={"Authorization": f"Bearer {tok.json()['access_token']}"}, timeout=30)
    caps.raise_for_status()
except Exception as exc:
    print(f"PROBE-FAILED {exc!r}")
    sys.exit(0)
print("" if caps.json().get("local_enabled") else "stack started without --with-watch (no host-folder mount)")
PYEOF
    )"
    if [[ "$watch_reason" == PROBE-FAILED* ]]; then
        echo -e "${RED}Watch phase: capabilities probe failed: ${watch_reason#PROBE-FAILED }${NC}" >&2
        watch_status=$EXIT_HARNESS
    elif [[ -n "$watch_reason" ]]; then
        echo -e "${YELLOW}⊘ Watch phase NOT RUN: ${watch_reason}${NC}" >&2
        NOT_MEASURED_PHASES+=("Watch phase (not run: ${watch_reason})")
    else
        # The import test seeds a bucket on the stack's own object store: hand it that store's
        # credentials from the minio container, never from a file and never printed.
        if [[ -z "${MINIO_ROOT_PASSWORD:-}" ]]; then
            _minio_cid="$(docker ps -q --filter "label=com.docker.compose.project=${ST_PROJECT}" \
                --filter "label=com.docker.compose.service=minio" | head -n1)"
            if [[ -n "$_minio_cid" ]]; then
                MINIO_ROOT_PASSWORD="$(docker exec "$_minio_cid" printenv MINIO_ROOT_PASSWORD)" || MINIO_ROOT_PASSWORD=""
                MINIO_ROOT_USER="${MINIO_ROOT_USER:-$(docker exec "$_minio_cid" printenv MINIO_ROOT_USER 2>/dev/null || true)}"
                export MINIO_ROOT_PASSWORD MINIO_ROOT_USER
            fi
        fi
        echo -e "${GREEN}Running E2E (watch sources, serial):${NC}"
        "$VENV_PY" -m pytest --base-url "$E2E_FRONTEND_URL" --backend-url "$E2E_BACKEND_URL" \
            --output="$E2E_ARTIFACT_DIR/playwright-watch" \
            backend/tests/e2e/test_watch_sources_e2e.py backend/tests/e2e/test_watch_sources_import_e2e.py \
            "${SKIP_REASONS[@]}" --junitxml="$E2E_ARTIFACT_DIR/e2e-watch.xml" || watch_status=$?
        watch_status=$(resolve_phase "$watch_status" "Watch phase (test_watch_sources_e2e.py, test_watch_sources_import_e2e.py)")
        # Both files must run: any skip here means a gate went quiet.
        enforce_skip_ceiling "Watch phase" "$watch_status" "$E2E_ARTIFACT_DIR/e2e-watch.xml" 0
    fi
fi

echo -e "${GREEN}junit reports and failure traces (playwright-<phase>/):${NC} $E2E_ARTIFACT_DIR"

# A real failure outranks a not-measured phase, and collapses to 1 rather than propagating
# pytest's own code: pytest's exit 4 means "usage error", which under this script's contract
# is NOT MEASURED, so propagating it would turn a broken invocation into a green-ish
# "verified nothing". A phase that did not reach a verdict at all is the harness failing (70).
final_failure=$(e2e_failure_code "$status" "$chat_status" "$visual_status" "$watch_status")
if [[ $final_failure -ne 0 ]]; then
    [[ $final_failure -ne 1 ]] && echo -e "${RED}HARNESS FAILED: a pytest phase ended without a verdict" \
        "(statuses $status/$chat_status/$visual_status/$watch_status); not a verdict on the code.${NC}" >&2
    exit "$final_failure"
fi
if [[ ${#NOT_MEASURED_PHASES[@]} -gt 0 ]]; then
    echo -e "${YELLOW}NOT MEASURED — the e2e suite ran without failing, but did not verify" \
        "what it claims to:${NC}" >&2
    for phase in "${NOT_MEASURED_PHASES[@]}"; do echo -e "${YELLOW}  ⊘ $phase${NC}" >&2; done
    exit "$EXIT_NOT_MEASURED"
fi
exit 0
