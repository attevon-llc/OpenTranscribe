#!/bin/bash
# shellcheck disable=SC2329 # the cleanup function is installed with `trap` and ShellCheck 0.12 reports a trap handler as never invoked when the script also calls `exit` (inventory/shell.md F6)
# The existing pre-merge gates, run against the release candidate.
#
# Deliberately delegates rather than reimplementing: run-integration-tests.sh is
# the canonical gate and already knows about the RUN_*-gated suites and both FIPS
# modes. A second definition of "the tests" would drift from it.
#
# Brings up (and destroys) its own isolated --fresh stack; the dev stack is neither required nor used.
#
# Runs AFTER `build`, on the legs it built (owner rule: build once, every check runs against
# those images). The stack is the dev chain (bind mounts, dev env, Vite frontend: what the gate's
# suites are written against) started with `--local-images <version>`, so the backend and engine
# containers run the SHIPPED backend and engine leg images, OS packages and ffmpeg included. Their
# image IDs are compared with legs.tsv here and again at `tag`. The nginx prod frontend is
# exercised by `rehearse`, which installs the built images the way a user does.
#
# The gate is leg 2a of scripts/test/test-matrix.sh, and that leg is this stage (R-4): the full
# integration gate with every overlay and the search harness, the full e2e suite, the frontend
# check, then the auth e2e (LDAP, Keycloak; PKI is leg 3-pki). One gate run per round, on the
# images that ship, instead of one on dev images and a second one here.
#
# OT_TEST_SHARDS=2|4 runs the same work on that many isolated stacks at once, every test on exactly
# one of them (scripts/release/test-shards.sh); 1, the default, is the single-stack path below.
#
# Exit: 0 pass · 1 failures · 3 precondition unmet

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT" || exit 2

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m'

# Severities from release-criteria.yaml; outcomes from here. Bidirectional — see
# criteria-lib.sh. Exported because the consumer lives across a file boundary.
export STAGE_ID=test
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"

# The gate runs on its OWN isolated --fresh stack, never the dev stack or the NAS data
# (rationale + configuration: fresh-stack-lib.sh). Torn down at exit, and again before the
# next run starts, so every run seeds identically.
# shellcheck source=scripts/release/fresh-stack-lib.sh
source "$SCRIPT_DIR/fresh-stack-lib.sh"
# shellcheck source=scripts/lib/stack-target.sh
source "$REPO_ROOT/scripts/lib/stack-target.sh"
FRESH_NAME="$(fresh_stack_name "$VERSION")"
PORT_OFFSET="${RELEASE_TEST_PORT_OFFSET:-400}"

fail_precondition() {
    record dev-stack-up fail "$1" "$2"
    echo -e "${RED}$1${NC}" >&2
    if [[ "$JSON_OUT" == "true" ]]; then
        printf '{"stage":"test","version":"%s","status":"fail","criteria":[%s],"next":["%s"]}\n' \
            "$VERSION" "$(criteria_json)" "$2"
    fi
    # Exit 3 (precondition unmet). Deliberately NOT via criteria_assert_all_checked: the gate
    # genuinely never ran, and reporting that as wiring drift (2) would bury the real reason.
    exit 3
}

# rc_reason <what> <rc>: the failure detail for a runner's exit code. 70 (sysexits.h EX_SOFTWARE)
# is the runners' "harness failed": no test verdict exists, so it is said, never read as a product
# failure, a pass or not-measured.
rc_reason() {
    if [[ "$2" == 70 ]]; then
        echo "HARNESS FAILED: $1 exited 70 (the runner broke; no test verdict)"
    else
        echo "$1 exited $2"
    fi
}

# frontend_proven_by <status.tsv>: true when the tree is clean and the file has a
# `1.1b<TAB>PASS<TAB><HEAD>` row (test-matrix.sh's status.tsv; a dirty run's commit ends in -dirty).
frontend_proven_by() {
    local head
    [[ -f "$1" ]] || return 1
    head="$(git rev-parse HEAD 2>/dev/null)" || return 1
    [[ -z "$(git status --porcelain 2>/dev/null)" ]] || return 1
    awk -F'\t' -v c="$head" '$1 == "1.1b" && $2 == "PASS" && $3 == c { found = 1 } END { exit !found }' "$1"
}

teardown_fresh() {
    if [[ "${RELEASE_TEST_KEEP:-0}" == "1" ]]; then
        echo "RELEASE_TEST_KEEP=1: leaving fresh deployment '$FRESH_NAME' up" >&2
        return
    fi
    fresh_stack_teardown "$FRESH_NAME"
}
trap teardown_fresh EXIT

PREFLIGHT_WHY="$(fresh_stack_preflight_before "$FRESH_NAME" 2>&1)" ||
    fail_precondition "preflight: ${PREFLIGHT_WHY}" "fix the cause above, then re-run the test stage"

# The legs `build` recorded: the images this stage runs and must find running.
LEGS_FILE=".release/${VERSION}/legs.tsv"
[[ -s "$LEGS_FILE" ]] || fail_precondition "no ${LEGS_FILE}: the test stage runs on the built legs" \
    "./scripts/release/release.sh build ${VERSION}"
# Every opentr.sh start this stage causes (run-dev-tests.sh's overlay start included) runs the
# legs and never builds: dev-test-overlays.sh's start_stack_or_die appends these flags.
export OT_GATE_START_FLAGS="--local-images ${VERSION}"

# The first-run wizard e2e consumes the wizard's one-time state, so the stack is brought up with
# the wizard still pending and it is completed right after that test (issue #1366).
export FRESH_STACK_DEFER_FIRST_RUN=1

# The gate's flags after --backend-only: leg 2a's `--full --all-overlays --search-quality`, spelled
# as the composable modes (--backend-only --e2e-only --frontend-only is --full). No --e2e-smoke:
# the full e2e suite runs, and its smoke files are part of it.
GATE_ARGS=(--e2e-only --frontend-only --all-overlays --search-quality)
FRONTEND_NOTE=""
# true: the frontend phase is decided later, where it would run (see frontend_phase below).
FRONTEND_DEFERRED=false
spare_frontend_phase() {
    GATE_ARGS=(--e2e-only --all-overlays --search-quality)
}
# frontend_row_exists <status.tsv>: leg 1.1b has ended, with any verdict (a row is written when it does).
frontend_row_exists() {
    [[ -f "$1" ]] && awk -F'\t' '$1 == "1.1b" { found = 1 } END { exit !found }' "$1"
}
# frontend_proof_wait <status.tsv>: wait for leg 1.1b's row, at most OT_FRONTEND_PROOF_WAIT_S (3600).
# Returns 1 on timeout; the caller then runs the frontend check itself. Never a skip.
frontend_proof_wait() {
    local deadline=$((SECONDS + ${OT_FRONTEND_PROOF_WAIT_S:-3600})) poll="${OT_FRONTEND_PROOF_POLL_S:-10}"
    until frontend_row_exists "$1"; do
        if ((SECONDS >= deadline)); then
            echo -e "${BLUE}leg 1.1b has no row in $1 after ${OT_FRONTEND_PROOF_WAIT_S:-3600} s${NC}" >&2
            return 1
        fi
        sleep "$poll"
    done
}
# frontend_phase: the frontend check, once, where the deferred decision falls due (the end of the
# backend gate, which is also where run-dev-tests.sh used to run it). Proven by a PASS row of leg
# 1.1b for this clean commit: not repeated. Anything else (FAIL, other commit, dirty tree, no row
# in time): run here. Sets FRONTEND_NOTE; returns the phase's exit code.
frontend_phase() {
    local rc=0
    frontend_proof_wait "$OT_FRONTEND_PROVEN_BY" || true
    if frontend_proven_by "$OT_FRONTEND_PROVEN_BY"; then
        FRONTEND_NOTE="frontend phase not repeated: leg 1.1b PASS on $(git rev-parse HEAD) in ${OT_FRONTEND_PROVEN_BY}"
        echo -e "${BLUE}${FRONTEND_NOTE}${NC}" >&2
        return 0
    fi
    FRONTEND_NOTE="frontend phase run here: no leg 1.1b PASS for this clean commit in ${OT_FRONTEND_PROVEN_BY}"
    echo -e "${BLUE}${FRONTEND_NOTE}${NC}" >&2
    ./scripts/test/run-dev-tests.sh --frontend-only || rc=$?
    return "$rc"
}
# T-13: the frontend phase is frontend-check.sh on the checkout, the same check matrix leg 1.1b's
# `frontend-build` hook runs. The caller passes OT_FRONTEND_PROVEN_BY=<status.tsv>: test-matrix.sh
# when this round's leg 1.1b already passed on this commit, the pipeline from the start (this leg
# does not wait for 1.1b, whose row may not exist yet). The row is checked here (clean tree, HEAD,
# PASS), so a stale or hand-set value only costs the skip, never the check.
if [[ -n "${OT_FRONTEND_PROVEN_BY:-}" ]]; then
    if frontend_proven_by "$OT_FRONTEND_PROVEN_BY"; then
        spare_frontend_phase
        FRONTEND_NOTE="frontend phase not repeated: leg 1.1b PASS on $(git rev-parse HEAD) in ${OT_FRONTEND_PROVEN_BY}"
    elif [[ -z "$(git status --porcelain 2>/dev/null)" ]] && ! frontend_row_exists "$OT_FRONTEND_PROVEN_BY"; then
        # Leg 1.1b is still running. The gate starts now and the frontend phase waits for its row.
        spare_frontend_phase
        FRONTEND_DEFERRED=true
        FRONTEND_NOTE="frontend phase decided after leg 1.1b ended (its proof, or run here): see the stage output (shards: shards/s1/shard.log)"
    else
        echo -e "${BLUE}OT_FRONTEND_PROVEN_BY=${OT_FRONTEND_PROVEN_BY} holds no leg 1.1b PASS for this clean commit: the frontend phase runs here${NC}" >&2
    fi
fi
[[ -z "$FRONTEND_NOTE" ]] || echo -e "${BLUE}${FRONTEND_NOTE}${NC}" >&2

echo -e "${BLUE}Starting isolated fresh stack '${FRESH_NAME}' (port offset +${PORT_OFFSET})${NC}" >&2
# One stack configuration for the whole stage (LOOP_SPEED_PLAN T2). The overlay set is owned by
# run-dev-tests.sh / dev-test-overlays.sh and only ASKED here, so the stack comes up with every
# overlay the gate needs and the gate recreates nothing. It includes the Keycloak and LDAP
# overlays, so run-auth-e2e.sh finds its identity providers up.
_flags="$(./scripts/test/run-dev-tests.sh --backend-only "${GATE_ARGS[@]}" --print-overlay-flags)" ||
    fail_precondition "could not resolve the gate's overlay set" \
        "./scripts/test/run-dev-tests.sh --backend-only ${GATE_ARGS[*]} --print-overlay-flags"
read -r -a OVERLAY_FLAGS <<<"$_flags"
echo -e "${BLUE}Overlays for the whole stage: ${OVERLAY_FLAGS[*]:-(none)}${NC}" >&2
# OT_TEST_SHARDS=2|4: the same gate on several isolated stacks at once, each test on exactly one
# (test-shards.sh, which records every criterion and exits). 1, the default, is the path below.
if [[ "${OT_TEST_SHARDS:-1}" != 1 ]]; then
    TESTED_FILE=".release/${VERSION}/tested-images.tsv"
    # shellcheck source=scripts/release/tested-legs-lib.sh
    source "$SCRIPT_DIR/tested-legs-lib.sh"
    HOST_ARCH="$(docker version --format '{{.Server.Arch}}' 2>/dev/null || echo amd64)"
    # shellcheck source=scripts/release/test-shards.sh
    source "$SCRIPT_DIR/test-shards.sh"
    if [[ "$FRONTEND_DEFERRED" == true ]]; then
        # The frontend phase belongs to the shard that runs the backend gate (`backend-all`), after
        # it: its result is that shard's `frontend` step, which test_shards_verdict reads like any other.
        eval "_ot_orig_$(declare -f test_shard_step)"
        test_shard_step() {
            _ot_orig_test_shard_step "$@"
            [[ "$4" == backend-all ]] || return 0
            local fe_rc=0
            frontend_phase || fe_rc=$?
            echo "frontend $fe_rc" >>"$5"
        }
    fi
    test_shards_main "$OT_TEST_SHARDS"
fi
# shellcheck disable=SC2086  # OT_GATE_START_FLAGS is a fixed, space-separated flag set
if ! fresh_stack_up "$FRESH_NAME" "$PORT_OFFSET" ${OVERLAY_FLAGS[@]+"${OVERLAY_FLAGS[@]}"} $OT_GATE_START_FLAGS; then
    fail_precondition "could not start the isolated fresh stack '${FRESH_NAME}'" \
        "./opentr.sh start dev --fresh ${FRESH_NAME} --port-offset ${PORT_OFFSET} ${OT_GATE_START_FLAGS}"
fi
if ! (exec 3<>/dev/tcp/127.0.0.1/"$POSTGRES_PORT") 2>/dev/null; then
    fail_precondition "nothing answering on 127.0.0.1:${POSTGRES_PORT} after the fresh stack started" \
        "./opentr.sh logs postgres"
fi
# The stack the gate will test is the fresh one, at this checkout's schema head, running this
# checkout's code: a stack that came up on a stale schema or another worktree's bind mount made a
# whole stage report meaningless failures (exit 3, not 1: nothing was measured).
st_target --fresh "$FRESH_NAME" || fail_precondition "cannot resolve the fresh stack '${FRESH_NAME}'" \
    "./opentr.sh start dev --fresh ${FRESH_NAME} --port-offset ${PORT_OFFSET}"
st_require schema-head code=bind healthy || fail_precondition \
    "stack-target refused the fresh stack '${FRESH_NAME}' (see the FAIL line above)" \
    "fix the cause named above, then re-run the test stage"
PREFLIGHT_WHY="$(fresh_stack_preflight_after "$FRESH_NAME" 2>&1)" ||
    fail_precondition "preflight: ${PREFLIGHT_WHY}" "fix the cause above, then re-run the test stage"
record dev-stack-up pass

# Record WHICH images this gate tests (scripts/test/stack-images.py, resolved by compose labels), and
# prove the backend and engine among them are the host-arch legs `build` recorded, by image ID.
# `tag` compares the same two IDs again, against legs.tsv as it stands then.
TESTED_FILE=".release/${VERSION}/tested-images.tsv"
# shellcheck source=scripts/release/tested-legs-lib.sh
source "$SCRIPT_DIR/tested-legs-lib.sh"
HOST_ARCH="$(docker version --format '{{.Server.Arch}}' 2>/dev/null || echo amd64)"
if ! python3 scripts/test/stack-images.py record --project "$ST_PROJECT" --out "$TESTED_FILE" >&2; then
    record tested-images-recorded not-measured "could not list the running images of ${ST_PROJECT}" \
        "python3 scripts/test/stack-images.py show --project ${ST_PROJECT}"
    parity_rc=1
elif ! legs_why="$(tested_images_are_built_legs "$LEGS_FILE" "$TESTED_FILE" "$HOST_ARCH")"; then
    record tested-images-recorded fail "the stack does not run the built legs: ${legs_why}" \
        "./scripts/release/release.sh build ${VERSION}, then re-run test (it starts with --local-images ${VERSION})"
    parity_rc=1
else
    record tested-images-recorded pass "backend and engine are the ${HOST_ARCH} legs of legs.tsv; all services in ${TESTED_FILE}"
fi

# First, on the untouched stack: run-e2e.sh excludes the `first_run` marker from every phase and
# the gates below dismiss the wizard, so this is the only place the wizard itself is exercised.
wizard_rc=0
./scripts/test/e2e/run-e2e-first-run.sh || wizard_rc=$?
fresh_stack_complete_first_run
if ((wizard_rc == 0)); then
    record first-run-wizard-e2e pass
else
    record first-run-wizard-e2e fail "$(rc_reason run-e2e-first-run.sh "$wizard_rc")" \
        "read the failing step above; re-run ./scripts/test/e2e/run-e2e-first-run.sh --fresh ${FRESH_NAME} on a new fresh stack"
fi

echo -e "${BLUE}Running the canonical pre-merge gate${NC}" >&2
rc=0
# ⚠️ Through run-dev-tests.sh, NOT run-integration-tests.sh directly.
#
# The gate itself is unchanged — run-dev-tests.sh delegates to the same
# run-integration-tests.sh with the same flags. What it adds is OVERLAY ORCHESTRATION, and
# that is why calling the gate directly was wrong: mock-asr and mock-llm are not running on
# a plain dev stack, so all 6 tests in test_lite_mode_mocked_providers.py skipped with
# "mock-asr and/or mock-llm containers not running". Measured 2026-09-08 on this stage: 14
# skips against the integration phase's ceiling of 7, so the phase reported NOT MEASURED and
# the release gate could not be counted AT ALL. Starting the overlays by hand here would be
# worse than delegating: `opentr.sh start dev --with-X` recreates the app services, so
# omitting any OTHER active overlay's flag silently un-configures it (see the measured
# GLADIA_API_BASE_URL case in scripts/lib/dev-test-overlays.sh). That library knows the full
# set; this stage must not keep a second copy of that knowledge.
#
# Same delegation argument as this file's header, applied one level out.
./scripts/test/run-dev-tests.sh --backend-only "${GATE_ARGS[@]}" || rc=$?
if [[ "$FRONTEND_DEFERRED" == true ]]; then
    fe_rc=0
    frontend_phase || fe_rc=$?
    ((rc == 0 && fe_rc != 0)) && rc=$fe_rc
fi

# ⚠️ run-dev-tests.sh reports NOT MEASURED as **5**, not 4 — deliberately, because 4 already
# means "operator abort" in the repo-wide release contract this stage runs under. Translate
# it, or an honest "a phase verified nothing" would be recorded as a plain failure.
if ((rc == 5)); then
    rc=4
fi

if ((rc == 0)); then
    record integration-gate pass "$FRONTEND_NOTE"
elif ((rc == 4)); then
    # Exit 4 = at least one phase declined to be counted (a mass-skipped phase, or a check
    # with no evidence). It is neither a pass nor a failure, and recording it as either has
    # already misled a release: the 2026-09-06 run recorded `integration-gate pass` on a gate
    # whose 733-second integration phase had printed NOT MEASURED for itself. Blocking, per
    # release-criteria.yaml — a release must not ship on a gate that verified nothing.
    record integration-gate not-measured "run-integration-tests.sh exited 4 (NOT MEASURED)" \
        "read the ⊘ phases above; each names what it declined to count and why"
else
    record integration-gate fail "$(rc_reason run-dev-tests.sh "$rc")" \
        "read the per-phase output above; re-run ./scripts/test/run-integration-tests.sh"
fi

# The browser sign-in through LDAP and Keycloak, on the same fresh stack (leg 2a's second half).
# Its identity providers came up with the stack (the overlay set above), and a run-auth-e2e.sh
# that has to start one passes OT_GATE_START_FLAGS. The running images are still recorded again
# and compared with legs.tsv afterwards: the safety net if any start ever drops those flags.
auth_rc=0
./scripts/test/run-auth-e2e.sh --fresh "$FRESH_NAME" --cleanup --skip-pki || auth_rc=$?
AFTER_AUTH_FILE=".release/${VERSION}/tested-images.after-auth.tsv"
if ((auth_rc != 0)); then
    record auth-e2e fail "$(rc_reason run-auth-e2e.sh "$auth_rc")" \
        "read the per-method summary above; re-run ./scripts/test/run-auth-e2e.sh --fresh ${FRESH_NAME} --cleanup --skip-pki"
elif ! python3 scripts/test/stack-images.py record --project "$ST_PROJECT" --out "$AFTER_AUTH_FILE" >&2; then
    record auth-e2e not-measured "could not list the running images of ${ST_PROJECT} after the auth run" \
        "python3 scripts/test/stack-images.py show --project ${ST_PROJECT}"
    auth_rc=1
elif ! legs_why="$(tested_images_are_built_legs "$LEGS_FILE" "$AFTER_AUTH_FILE" "$HOST_ARCH")"; then
    record auth-e2e fail "the auth run left the stack off the built legs: ${legs_why}" \
        "start the identity providers with the stack (the overlay union), never from run-auth-e2e.sh"
    auth_rc=1
else
    record auth-e2e pass
fi
((auth_rc != 0 && rc == 0)) && rc=1

# Both halves of the contract. Reachable on both outcomes — the gate above always records
# one — so this cannot convert a test failure (1) into a wiring-misuse exit (2).
((wizard_rc != 0 && rc == 0)) && rc=1
((${parity_rc:-0} != 0 && rc == 0)) && rc=1
criteria_assert_all_checked

if [[ "$JSON_OUT" == "true" ]]; then
    printf '{"stage":"test","version":"%s","status":"%s","criteria":[%s],"next":%s}\n' \
        "$VERSION" "$([[ $rc -eq 0 ]] && echo pass || echo fail)" "$(criteria_json)" \
        "$([[ $rc -eq 0 ]] && echo '["scan"]' || echo '["fix the failing suites"]')"
fi
exit $rc
