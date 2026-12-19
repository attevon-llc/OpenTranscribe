#!/bin/bash
# shellcheck disable=SC2329 # _rit_remove_scratch is passed by name to tds_sweep_at_exit, which ShellCheck cannot follow
# OpenTranscribe — canonical local test gate (issue #21)
#
# Runs the COMPLETE backend test suite against the live dev stack. Phase numbers match the
# `# N.` headings in the body below, which are authoritative if this list ever drifts:
#   0. signature-scoped sweep of orphaned test data from earlier killed runs (unconditional)
#   1. unit/API tests (includes S3/OpenSearch tests via auto-detection)
#   2. the security suites re-run under FIPS_MODE=true (phase 1 already ran them with it off)
#   3. integration-marked tests (-m integration), then 3b: venv-vs-container dependency parity
#   4. gpu-marked tests (-m gpu) — deselected everywhere else, so this is their
#      only run; each module keeps its own runtime skip guard for CPU-only hosts
#   5. model-vs-schema drift (RUN_SCHEMA_DRIFT_TESTS) — needs the migrated DB,
#      then 5b: DB session lifetime audit (no transaction held across slow work)
#   6. collection determinism (two processes must collect the same test ids)
#   7. mutation ratchet (last mutation run vs scripts/test/mutation-baselines.tsv; never runs mutmut)
#   8. optional --search-quality   9. optional --e2e-smoke   10. optional --cleanup (dry run)
#
# GitHub Actions only runs the subset that fits a bare runner — THIS script
# is the pre-merge source of truth. Requires: ./opentr.sh start dev
#
# Usage:
#   ./scripts/test/run-integration-tests.sh                # full gate
#   ./scripts/test/run-integration-tests.sh --fresh NAME   # gate an isolated otfresh-NAME stack (or --project P)
#   ./scripts/test/run-integration-tests.sh --coverage     # + coverage report (term + $GATE_ARTIFACT_DIR/coverage.xml)
#   ./scripts/test/run-integration-tests.sh --artifacts DIR  # keep junit XML, coverage and run.log under DIR/backend
#                                                       # (OT_ARTIFACTS_DIR; scripts/lib/artifacts-dir.sh)
#   ./scripts/test/run-integration-tests.sh --e2e-smoke    # + browser smoke tests
#   ./scripts/test/run-integration-tests.sh --search-quality  # + corpus relevance harness
#   ./scripts/test/run-integration-tests.sh --cleanup      # + orphaned test-user dry run
#   ./scripts/test/run-integration-tests.sh --skip-gpu     # drop the GPU phase
#   ./scripts/test/run-integration-tests.sh --overlay-only # ONLY the overlay_gated integration tests (needs --with-mock-asr/--with-mock-llm up)
#   ./scripts/test/run-integration-tests.sh --host-venv    # pytest on backend/venv: quick loop, NOT the shipped env
# pytest phases run by default INSIDE the stack's own backend image (scripts/lib/gate-container.sh).
#
# A bare `--fresh NAME` stack has NO overlays (mock LLM, mock ASR, identity providers, watch), so the
# overlay-gated tests skip and the skip-watched phases report NOT MEASURED. To gate a throwaway stack,
# run it through scripts/test/run-dev-tests.sh (`--backend-only --fresh NAME --all-overlays`), which starts
# the overlays on that stack and tears them down again.

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
VENV_PY="$PROJECT_ROOT/backend/venv/bin/python"

# Evidence runs never select by change or by previous outcome (testmon, last-failed, stepwise):
# refuse them in the arguments or PYTEST_ADDOPTS, and pass NO_SELECT to every pytest below.
# shellcheck source=scripts/lib/no-selection.sh
source "$PROJECT_ROOT/scripts/lib/no-selection.sh"
refuse_selection_flags "$@"

# shellcheck source=../lib/artifacts-dir.sh
source "$SCRIPT_DIR/../lib/artifacts-dir.sh"

# ⚠️ `-rs` on EVERY pytest phase, deliberately.
#
# No phase printed skip reasons, so the 2026-09-06 gate's 21 + 18 + 78 + 56 skips had no
# recorded cause anywhere — including the 21 that made the biggest phase report NOT MEASURED.
# Diagnosing them meant re-running a 733-second phase by hand. That is the #431 trap in its
# purest form and it is one flag per phase to fix, at zero runtime cost.
#
# `--durations` is here for the same reason: the phases that pass `-o addopts=""` drop
# pyproject's `--durations=25` along with `-n auto`, so the slowest phase in the gate was also
# the only one with no attribution of where its time went.
SKIP_REASONS=(-rs)
DURATIONS=(--durations=25)

COVERAGE=false
E2E_SMOKE=false
SEARCH_QUALITY=false
CLEANUP=false
RUN_GPU=true
OVERLAY_ONLY=false
PYTEST_RUNTIME="${GATE_PYTEST_RUNTIME:-container}"
TARGET_ARGS=()
while [ $# -gt 0 ]; do
    arg="$1"
    shift
    case "$arg" in
        --fresh | --project)
            [ $# -gt 0 ] || {
                echo -e "${RED}$arg needs a value${NC}"; exit 2
            }
            TARGET_ARGS=("$arg" "$1"); shift
            ;;
        --coverage) COVERAGE=true ;;
        --e2e-smoke) E2E_SMOKE=true ;;
        --search-quality) SEARCH_QUALITY=true ;;
        --cleanup) CLEANUP=true ;;
        --skip-gpu) RUN_GPU=false ;;
        --overlay-only) OVERLAY_ONLY=true ;;
        --host-venv) PYTEST_RUNTIME=host ;;
        --in-container) PYTEST_RUNTIME=container ;;
        --artifacts)
            [ $# -gt 0 ] || {
                echo -e "${RED}--artifacts needs a directory${NC}"; exit 2
            }
            artifacts_set_root "$1"; shift
            ;;
        -h | --help)
            grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0
            ;;
        *)
            echo -e "${RED}Unknown option: $arg${NC}"; exit 2
            ;;
    esac
done

# Where per-phase junit XML (and coverage.xml) lands, so `scripts/test/analyze-test-timing.py` has
# something to read and a skip can be attributed after the fact. An explicit GATE_ARTIFACT_DIR
# wins (run-dev-tests.sh points it at its own report dir), then <OT_ARTIFACTS_DIR>/backend, then
# the legacy /tmp default. Decided here, after the arguments, so --artifacts can set it.
GATE_ARTIFACT_DIR="${GATE_ARTIFACT_DIR:-$(artifacts_dir backend "${REPORT_DIR:-/tmp/ot-integration-gate}")}"
mkdir -p "$GATE_ARTIFACT_DIR"
artifacts_tee_log backend

# shellcheck source=scripts/lib/port.sh
source "$SCRIPT_DIR/../lib/port.sh"

echo -e "${BLUE}========================================${NC}"
echo -e "${BLUE}  OpenTranscribe local test gate${NC}"
echo -e "${BLUE}========================================${NC}"

# --- Preconditions -----------------------------------------------------------
if [ ! -x "$VENV_PY" ]; then
    echo -e "${RED}backend/venv not found — create it per CLAUDE.md first.${NC}"
    exit 1
fi

# --- BEGIN stack-probe ---
# The stack is RESOLVED through compose labels (scripts/lib/stack_target.py), never guessed from
# the stock ports: a gate pointed at an isolated stack used to pass this precondition on whatever
# else listened on 5176 (another project's Postgres) and then ran against the wrong database.
# `--fresh NAME` / `--project P` pick it explicitly; otherwise COMPOSE_PROJECT_NAME, the owner of
# an exported POSTGRES_PORT, or the one live project. st_target exports the OBSERVED ports, so
# every phase below (and conftest) reads the same stack. Codes are the library's (20-28).
# shellcheck source=../lib/stack-target.sh
source "$SCRIPT_DIR/../lib/stack-target.sh"
_st_rc=0
st_target "${TARGET_ARGS[@]}" || _st_rc=$?
if [ "$_st_rc" -ne 0 ]; then
    echo -e "${RED}Dev stack not resolved (stack-target exit $_st_rc)${NC}"
    echo -e "Start it with: ${YELLOW}./opentr.sh start dev${NC}, or pass --fresh NAME / --project P"
    exit "$_st_rc"
fi
echo -e "Stack:      ${GREEN}project=$ST_PROJECT${NC}"
st_require healthy schema-head code=bind || exit $?
PG_PORT="${POSTGRES_PORT:?st_target observed no Postgres port}"
S3_PORT="${MINIO_PORT:-}"
OS_PORT="${OPENSEARCH_PORT:-}"
MISSING=()
port_open "$PG_PORT" || MISSING+=("Postgres ($PG_PORT)")
if [ ${#MISSING[@]} -gt 0 ]; then
    echo -e "${RED}Dev stack not reachable: ${MISSING[*]}${NC}"
    echo -e "Start it with: ${YELLOW}./opentr.sh start dev${NC}"
    exit 1
fi

echo -e "Postgres:   ${GREEN}up ($PG_PORT)${NC}"
STACK_INCOMPLETE=()
if [ -n "$S3_PORT" ] && port_open "$S3_PORT"; then
    echo -e "MinIO:      ${GREEN}up ($S3_PORT) — S3 tests enabled${NC}"
else
    echo -e "MinIO:      ${YELLOW}down — S3-backed tests cannot run${NC}"
    STACK_INCOMPLETE+=("MinIO (${S3_PORT:-unpublished})")
fi
if [ -n "$OS_PORT" ] && port_open "$OS_PORT"; then
    echo -e "OpenSearch: ${GREEN}up ($OS_PORT) — search tests enabled${NC}"
else
    echo -e "OpenSearch: ${YELLOW}down — search-backed tests cannot run${NC}"
    STACK_INCOMPLETE+=("OpenSearch (${OS_PORT:-unpublished})")
fi
# --- END stack-probe ---
echo ""

# The integration, GPU and e2e phases talk to the stack's Redis (deletion seeds, orphan sweep,
# chat cache, and the e2e fixtures that seed through app code). Without REDIS_* they fell back
# to localhost:5177 with no password (or the in-network name `redis`) and ~90 integration
# tests failed on a perfectly healthy stack. The e2e phase was left out when this was first
# fixed, so its fixtures hit AuthenticationError against the P3.2 gate's stack.
#
# Each variable an operator exported wins on its own; the ones missing are resolved from the
# compose project's own containers. That matters because an operator pointing a shell at a
# --fresh stack exports the PORT and not the password: the old "resolve only when REDIS_HOST is
# unset" rule then handed every phase a port with no password.
#
# The unit and FIPS phases get the opposite, NO Redis variables at all (see UNIT_ENV): the
# suite's memory-path tests assume no Redis, and exporting it to them flips ~10 of those to the
# Redis path and fails them (measured 2026-10-28: 63 failures instead of 54).
# --- BEGIN stack-redis-env ---
# st_target (stack-probe, above) exported the stack's OBSERVED REDIS_PORT and the backend
# container's REDIS_PASSWORD, so a --fresh stack's port always arrives with its password.
REDIS_ENV=()
_backend="$(st_container backend)" || _backend=""
if [ -n "${REDIS_PORT:-}" ]; then
    REDIS_ENV=(env "REDIS_HOST=${REDIS_HOST:-localhost}" "REDIS_PORT=$REDIS_PORT" "REDIS_PASSWORD=${REDIS_PASSWORD:-}")
else
    echo -e "${YELLOW}⚠ could not resolve the stack's Redis host port; tests needing Redis will fail${NC}"
fi
# Every phase that must NOT see the stack's Redis runs under this, so an operator's export
# cannot reach it either.
# They get no engine either (the default test environment has none, so the "no engine" refusal
# paths stay reachable): the unit suites that need one install `fake_text_engine`.
UNIT_ENV=(env -u REDIS_HOST -u REDIS_PORT -u REDIS_PASSWORD -u REDIS_URL -u CELERY_BROKER_URL -u OT_ENGINE_URL -u OT_ENGINE_INTERNAL_SECRET_FILE)
# --- END stack-redis-env ---

# The live phases (integration, gpu-marked) call the stack's engine through the app's own client,
# which finds it by OT_ENGINE_URL + OT_ENGINE_INTERNAL_SECRET_FILE. Neither is in a gate
# container's environment (the engine publishes no port), so resolve them from the stack's
# ot-engine container: scripts/lib/gate-engine-env.sh. Only the secret's PATH is handled here.
# --- BEGIN stack-engine-env ---
# shellcheck source=../lib/gate-engine-env.sh
source "$SCRIPT_DIR/../lib/gate-engine-env.sh"
ENGINE_ENV=()
_engine_kv=()
while IFS= read -r _engine_line; do
    [ -z "$_engine_line" ] || _engine_kv+=("$_engine_line")
done < <(gate_engine_env)
[ "${#_engine_kv[@]}" -eq 0 ] || ENGINE_ENV=(env "${_engine_kv[@]}")
# --- END stack-engine-env ---

# Every pytest phase invokes "$PYTEST_PY": backend/venv, or the stack's image via the shim.
# shellcheck source=../lib/gate-container.sh
source "$SCRIPT_DIR/../lib/gate-container.sh"
# shellcheck source=../lib/gate-synonyms-dir.sh
source "$SCRIPT_DIR/../lib/gate-synonyms-dir.sh"
gc_setup "$PYTEST_RUNTIME" "$_backend" || {
    echo -e "${RED}pytest runtime not ready (--host-venv for a quick host run)${NC}"; exit 1
}

# Fixtures that synthesise their input (`-f lavfi -i sine=...`) need an ffmpeg with the lavfi device;
# the image's pinned ffmpeg has no devices. Use the engine's test build of the SAME release
# (scripts/engine/engine-test-ffmpeg.sh, built once per ffmpeg.sh and shared by every worktree), not a
# second one. Its install is mounted into the gate container by gate-container-python.sh. A build
# that fails is reported, and the tests that need it fail with their own message.
if [ -z "${OT_ENGINE_TEST_FFMPEG:-}" ]; then
    if _test_ffmpeg="$("$SCRIPT_DIR/../engine/engine-test-ffmpeg.sh" | tail -n 1)" && [ -x "$_test_ffmpeg" ]; then
        export OT_ENGINE_TEST_FFMPEG="$_test_ffmpeg"
    else
        echo -e "${YELLOW}⚠ could not provide the engine's test ffmpeg; tests that synthesise media with lavfi will fail${NC}"
    fi
fi

cd "$PROJECT_ROOT/backend"

COV_ARGS=()
if $COVERAGE; then
    COV_ARGS=(--cov=app --cov-report=term-missing "--cov-report=xml:$GATE_ARTIFACT_DIR/coverage.xml")
fi

# The security suites re-run under FIPS_MODE=true.
#
# ⚠️ There is deliberately NO `GATES=(RUN_PKI_TESTS=true ...)` array here any more, and
# re-adding one is a regression. It exported seven `RUN_*` variables that **no test read**:
# the module-level `skipif` gates were removed from all eight files (each now opens
# `# Runs by DEFAULT. This module was gated behind RUN_<X>_TESTS...`) and the array was left
# behind. Setting a variable nothing reads is not coverage — it is a phase name that describes
# a mechanism that no longer exists.
#
# `tests/unit/tooling/test_gate_run_env_vars_are_live.py` fails on any `RUN_*` this script sets that
# no test reads through a LIVE expression. Its predecessor could not catch this: it matched the
# variable name as a plain substring over the whole file, and every one of these files still
# *mentions* its dead variable in the comment quoted above — a guard that could not fail, in
# the file written to prevent tests that cannot fail.
#
# ⚠️ `FIPS_MODE=true` IS live (`app/core/config.py` reads it at import), so the FIPS pass below
# is a real claim and stays. What went with the dead variables is the *second* pass: with the
# gates gone these files are ordinary members of the Unit/API suite, so a FIPS-**off** pass over
# them re-ran, byte for byte, tests phase 1 had just run. Measured on the 2026-09-07 gate's own
# junit artifacts: all 394 ids in `gated-fips-off.xml` also appear in `unit.xml` — 0 missing —
# so deleting that phase removed 394 duplicate EXECUTIONS and zero tests.
FIPS_MODE_SUITES=(tests/pki_auth tests/api/test_mfa_security.py
    tests/api/test_llm_settings.py tests/api/test_fedramp_compliance.py
    tests/api/test_fedramp_controls.py tests/api/test_fips_140_3.py
    tests/api/test_auth_config_service.py tests/api/test_admin_security.py)

FAILED_PHASES=()
SKIPPED_PHASES=() # phases that exited 4 = NOT MEASURED (verified nothing, but did not fail)
# Every phase is timed (LOOP_SPEED_PLAN M1): a UTC start stamp under the banner and a
# `duration_s=` line at the end, so where a gate's minutes went is read from the log instead of
# reconstructed from junit timestamps and file mtimes. Banner/title text is unchanged.
phase_clock_start() {
    PHASE_T0=$SECONDS
    echo "started $(date -u +%FT%TZ)"
    # Load and workers make runs comparable (one suite took 20, 38 and 44 min in a day). Workers:
    # the last `-n` after `pytest`; else `-o addopts=` is serial, and neither means `-n auto`.
    local workers=n/a prev='' arg seen_pytest=0 no_addopts=0
    for arg in "$@"; do
        if ((seen_pytest)); then
            [[ $prev == -n || $prev == --numprocesses ]] && workers=$arg
            [[ $arg == addopts=* ]] && no_addopts=1
        fi
        [[ $arg == pytest ]] && seen_pytest=1
        prev=$arg
    done
    if [[ $workers == n/a ]] && ((seen_pytest)); then
        if ((no_addopts)); then workers=1; else workers='auto (pyproject addopts)'; fi
    fi
    local load
    load=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null) || load='unknown'
    echo "host load_1_5_15=$load cpus=$(nproc 2>/dev/null || echo 0) pytest_workers=$workers"
}
phase_clock_end() {
    echo "duration_s=$((SECONDS - PHASE_T0))"
}

run_phase() {
    local title=$1; shift
    local rc=0
    echo -e "${BLUE}--- $title ---${NC}"
    phase_clock_start "$@"
    "$@" || rc=$?
    phase_clock_end
    # Exit 4 is "NOT MEASURED", distinct from both pass and fail. Only the mutation ratchet
    # emits it today: it skips modules with no run log on purpose (a measurement is 30-90
    # minutes and stays opt-in), but with no logs at all it was exiting 0 and this function
    # printed "passed" for a check that examined nothing. A phase that verified nothing must
    # not read as a phase that verified everything.
    if ((rc == 0)); then
        echo -e "${GREEN}✓ $title passed${NC}\n"
    elif ((rc == 4)); then
        echo -e "${YELLOW}⊘ $title NOT MEASURED — proves nothing, not counted as a pass${NC}\n"
        SKIPPED_PHASES+=("$title")
    else
        echo -e "${RED}✗ $title FAILED${NC}\n"
        FAILED_PHASES+=("$title")
    fi
}

#: Skips this phase may legitimately report: ZERO. Derived 2026-10-30, replacing the 2026-09-07
#: derivation of 7.
#:
#: The 7 were 4 skips in test_fusion_strategy_switch.py ("7 matching chunks, needs >=10") and 3 in
#: test_rag_eval_harness.py ("the QMSum manifest was injected into a different cluster"): one class,
#: tests that asserted on whatever corpus the target deployment happened to hold. On a fresh
#: isolated stack it was really 13 (all 6 fusion + 3 rag-eval + the 4 hybrid completeness tests,
#: which skipped without an exported ML Commons model id, a variable nothing set), and on a corpus-rich dev
#: stack 7 was a different seven from the documented ones. That is a ceiling absorbing a
#: permanently-skipping test class, not measuring anything.
#:
#: Now no test in this phase depends on deployment data or an operator-exported variable:
#:   fusion     seeds its own throwaway index (embedded by the stack's own model) and deletes it
#:   rag-eval   injects a QMSum-format fixture under a pytest-<hex> seed and purge_injected()s it
#:   hybrid     the corpus and the queries are embedded by the app's own provider (the engine),
#:              through tests/fixtures/search_embedder.py; with no engine answering, the tests FAIL
#:              with the reason instead of skipping
#: The multi_gpu and opt_in_gate deselections below are unchanged.
#:
#: ⚠️ RE-DERIVE this number, never raise it to make a phase pass. Every skip is either a gate that
#: should be running (fix the gate), a test that cannot run here (give it a NAMED marker and
#: deselect it, so it is visibly absent rather than silently counted), or dead (delete it). A skip
#: is the one outcome that looks like a pass and proves nothing. Measured with the stack's overlays
#: the release `test` stage brings up (mock-llm, mock-asr) -- run-dev-tests.sh starts them.
INTEGRATION_SKIP_CEILING="${INTEGRATION_SKIP_CEILING:-0}"

#: The GPU phase gets the same treatment. It previously had NO ceiling at all and reported
#: `✓ passed` on 8 passed / 18 skipped — 69% of the phase unmeasured, under a green tick.
#: Measured 2026-09-06: 18 skips, of which 6 were multi_gpu (now deselected) leaving 12, all
#: container-only Python diarization suites (test_diarization_perf_gates 6,
#: test_diarization_regression 2, test_diarizer_lifecycle 3, test_worker_shutdown_vram 1). Those
#: suites are deleted with the Python diarizer (v0.8.0); the engine's real-GPU tests are
#: ./scripts/test/run-diarization-gpu-tests.sh. ⚠️ Re-derive this number at the next gate run: it is
#: the old measurement, and a ceiling above the real skip count hides new skips.
GPU_SKIP_CEILING="${GPU_SKIP_CEILING:-12}"

#: ⚠️ EVERY pytest phase in this script needs a ceiling, and for a long time only two had one.
#: The three biggest — Unit/API (13,622 tests), the FIPS pass (394) and the drift phase (3) —
#: went through plain `run_phase`, so **99% of the gate by test count could mass-skip and still
#: print `✓ Unit/API suite passed`**. That is the same silent-skip trap the integration phase's
#: ceiling exists for, on twenty times the surface. `tests/unit/tooling/test_gate_phase_skip_accounting.py`
#: now fails if a pytest-invoking phase is added here without one.
#:
#: All three numbers below are DERIVED from the junit artifacts of the 2026-09-07 gate run
#: (`$GATE_ARTIFACT_DIR/*.xml`, 05:55-06:40, host load average 15.9), not chosen. Re-derive with:
#:   python3 -c "import xml.etree.ElementTree as E,sys;r=E.parse(sys.argv[1]).getroot();
#:               print(sum(int(t.get('skipped')) for t in r.iter('testsuite')))" /tmp/ot-integration-gate/unit.xml
#: Never raise one to make a phase pass.

#: Unit/API: 13,622 collected, **151 skipped**, every one attributed by `-rs`:
#:   38  RUN_SEARCH_QUALITY_TESTS  — corpus harness, has its own opt-in phase (--search-quality)
#:   73  route-coverage backlog    — "No frontend call site found" (33 + 26 + 8 + 4 + 2)
#:   14  HF_TOKEN / HUGGINGFACE_TOKEN not set
#:    7  need live Redis+OpenSearch+MinIO from outside the pytest conftest
#:    4  need backend/venv-eval + an OpenAI-compatible server on :5195
#:    3  RUN_SCHEMA_DRIFT_TESTS    — has its own phase below
#:    3  AUDIT_LOG_TO_OPENSEARCH=false, forced off by conftest (savepoints can't undo index writes)
#:    3  Redis cache db=1 / real eviction not reachable
#:    2  an OpenAI-compatible server on :5195
#:    2  release stages that predate criteria-lib.sh and carry inline copies
#:    1  MinIO reachable, so the real storage path is covered elsewhere
#:    1  no CUDA device on this host
#: A DEGRADED stack pushes this over the ceiling on purpose: with MinIO or OpenSearch down,
#: dozens of suites skip and exit 0, which is precisely the outcome that must not read as a pass.
#:
#: ⚠️ It is EXACT-today, like the other two ceilings, so the first new skip trips it. That is
#: deliberate and the correct response is to look, not to add one. The volatile component is the
#: 73-skip route-coverage backlog: adding an API route with no frontend caller legitimately adds
#: a skip here. The fix for that class is the one backend/tests/CLAUDE.md already prescribes —
#: give a permanently-skipping test a NAMED marker and DESELECT it, so it is visibly absent
#: rather than silently counted toward this number — not a bigger ceiling.
UNIT_SKIP_CEILING="${UNIT_SKIP_CEILING:-151}"

#: FIPS pass: 394 collected, **2 skipped** — both the AUDIT_LOG_TO_OPENSEARCH pair above.
#: Identical in the FIPS-off artifact, so this is a property of the suites, not of FIPS mode.
FIPS_SKIP_CEILING="${FIPS_SKIP_CEILING:-2}"

#: Model-vs-schema drift: 3 tests, and the phase SETS the variable that gates them, so a skip
#: here means the gate it opens has stopped working. Zero is the only honest ceiling — this
#: phase's whole purpose is that `RUN_SCHEMA_DRIFT_TESTS` used to be set nowhere pre-merge.
SCHEMA_DRIFT_SKIP_CEILING="${SCHEMA_DRIFT_SKIP_CEILING:-0}"

#: Search quality (opt-in, --search-quality): same shape — the phase sets
#: RUN_SEARCH_QUALITY_TESTS itself, so any skip is the gate failing to open. The suite
#: self-seeds its own corpus (tests/fixtures/search_corpus.py), so it does not depend on
#: whatever happens to be in the deployment.
SEARCH_QUALITY_SKIP_CEILING="${SEARCH_QUALITY_SKIP_CEILING:-0}"

#: Tests that cannot run on THIS deployment are DESELECTED by marker, not skipped: a
#: deselected test is visibly absent from the count, a skipped one silently inflates it
#: toward the ceiling and buries the skips that mean something. The marker is registered in
#: backend/pyproject.toml with the reason it exists.
#:
#: ⚠️ Deselection is CONDITIONAL, not permanent. `multi_gpu` tests need a running
#: celery-worker-gpu-scaled — the topology `--gpu-scale` creates — and NOT merely a second card, so deselecting them unconditionally
#: would hide real coverage on a host that can run them (root CLAUDE.md: GPU 2 is usable by
#: this project, and treating this host as single-GPU is a documented cost, not a safe
#: default). So the topology is DETECTED, and the choice is printed: a deselection nobody can
#: see is the same failure as a silent skip.
# shellcheck source=../lib/compose-project.sh
source "$SCRIPT_DIR/../lib/compose-project.sh"
# Refuse an `otfresh-*` project that is not really isolated (live data attached) before any phase.
assert_fresh_stack_isolated
multi_gpu_topology_present() {
    [[ -n "$(overlay_container_name celery-worker-gpu-scaled)" ]] && return 0
    return 1
}
if multi_gpu_topology_present; then
    MULTI_GPU_FILTER=""
    echo -e "${GREEN}multi-GPU worker topology detected — multi_gpu tests WILL run${NC}"
else
    MULTI_GPU_FILTER=" and not multi_gpu"
    echo -e "${YELLOW}no celery-worker-gpu-scaled container — multi_gpu tests"
    echo -e "  DESELECTED (not skipped). Run them with: ./opentr.sh start dev --gpu-scale${NC}"
fi
#: `opt_in_gate` tests are always deselected here (not counted as skips): RUN_INDEX_AUDIT's
#: audit is driven by hand (`-m "integration and opt_in_gate"`).
OPT_IN_FILTER=" and not opt_in_gate"
#: `host_venv_only` tests need a package the gate image deliberately lacks (the eval-only metric
#: engine, a licence boundary: backend/requirements-eval.txt), so the container runtime deselects
#: them here as the unit phase does. Left selected, test_rag_eval_harness's scoring test skipped
#: in every container gate and the phase, ceiling 0, reported NOT MEASURED.
HOST_VENV_ONLY_FILTER=""
if [ "$PYTEST_RUNTIME" = container ]; then
    HOST_VENV_ONLY_FILTER=" and not host_venv_only"
fi
INTEGRATION_SELECTION="${INTEGRATION_SELECTION:-integration$MULTI_GPU_FILTER$OPT_IN_FILTER$HOST_VENV_ONLY_FILTER}"
#: --overlay-only selects by the `overlay_gated` marker (backend/pyproject.toml), never by a file
#: list, so a new overlay-gated test is picked up the moment it carries the marker and
#: tests/unit/tooling/test_overlay_gated_selection.py fails when it forgets to. Every other phase of this
#: gate is already run by the release `test` stage, which is the point of the mode.
if $OVERLAY_ONLY; then
    INTEGRATION_SELECTION="integration and overlay_gated"
    # These tests run only to execute against their overlays: a skip is a vacuous pass.
    INTEGRATION_SKIP_CEILING=0
fi
GPU_SELECTION="${GPU_SELECTION:-gpu and not integration$MULTI_GPU_FILTER$HOST_VENV_ONLY_FILTER}"

# Like run_phase, but a phase that SKIPPED more than the ceiling is NOT MEASURED.
#
#   run_phase_watching_skips <title> <ceiling> <command...>
#
# ⚠️ The ceiling is a POSITIONAL PARAMETER, never a `PHASE_SKIP_CEILING=N
# run_phase_watching_skips ...` command prefix, and the difference is not cosmetic.
# **A prefix assignment on a shell FUNCTION call is exported into that function's child
# processes** — it is not scoped to the call the way it is for an external command. Measured:
#
#     $ bash -c 'f(){ env | grep -c "^LEAK="; }; LEAK=151 f; echo "after:[${LEAK:-unset}]"'
#     1
#     after:[unset]
#
# So every phase below ran **pytest** with `PHASE_SKIP_CEILING=<this phase's ceiling>` in its
# environment. That leaked into the gate's own self-test: `tests/unit/
# test_integration_gate_skip_ceiling.py` drives this function through `bash -c`, its harness
# inherited the ambient 151 rather than using its own 5, and three of its cases were red in
# the gate for a reason that had nothing to do with what they check. A positional parameter
# cannot leak anywhere — the same shape `scripts/test/e2e/run-e2e.sh`'s `enforce_skip_ceiling`
# already has, which is immune by construction.
#
# The ceiling comes SECOND, after the title, on purpose: `tests/unit/
# test_gate_phase_coverage.py` identifies a phase by matching `run_phase\w* "<title>"`, so
# putting it first would break a guard in a file this change does not own.
#
# Output is teed rather than captured, so the run still streams; PIPESTATUS carries
# pytest's real exit code past the pipe.
run_phase_watching_skips() {
    local title=$1 ceiling=$2; shift 2
    # A missing or garbled ceiling would otherwise shift the whole command left by one
    # argument and run something nobody wrote — most likely `pytest` with the ceiling's
    # intended value as a path. Loud, and recorded as a FAILED phase: a misconfigured
    # dispatcher must never be able to report a pass.
    if [[ ! "$ceiling" =~ ^[0-9]+$ ]]; then
        echo -e "${RED}✗ $title MISCONFIGURED — argument 2 must be the skip ceiling," \
            "got '$ceiling'${NC}\n"
        FAILED_PHASES+=("$title (bad skip-ceiling argument)")
        return
    fi
    record_phase_argv "$@"
    local rc=0
    local out
    out=$(mktemp "${RUN_SCRATCH:-${TMPDIR:-/tmp}}/phase.XXXXXX")
    echo -e "${BLUE}--- $title ---${NC}"
    # `|| true` here would CLOBBER PIPESTATUS — it becomes the status of `true`,
    # so a genuinely failing phase was recorded as neither failed nor skipped.
    # Caught by this function's own self-test; disable errexit around the pipe
    # instead, which leaves PIPESTATUS intact.
    phase_clock_start "$@"
    set +e
    "$@" 2>&1 | tee "$out"
    rc=${PIPESTATUS[0]}
    set -e
    phase_clock_end

    local skipped
    skipped=$(grep -oE '[0-9]+ skipped' "$out" | tail -1 | grep -oE '^[0-9]+' || echo 0)
    rm -f "$out"

    if ((rc == 0)) && ((skipped > ceiling)); then
        echo -e "${YELLOW}⊘ $title NOT MEASURED — $skipped test(s) skipped, ceiling is ${ceiling}${NC}"
        echo -e "  Exit 0 with mass skips is indistinguishable from a real pass. Something the"
        echo -e "  suite needs is unreachable, or a gate has started skipping silently."
        echo -e "  Every phase runs with -rs: grep the output above for 'SKIPPED' to see why.\n"
        SKIPPED_PHASES+=("$title")
        return
    fi
    if ((rc == 0)); then
        echo -e "${GREEN}✓ $title passed${NC} (${skipped} skipped)\n"
    else
        echo -e "${RED}✗ $title FAILED${NC}\n"
        FAILED_PHASES+=("$title")
    fi
}

# shellcheck source=scripts/lib/gate-tail-phases.sh
source "$PROJECT_ROOT/scripts/lib/gate-tail-phases.sh"
T4_PID=""

# 0. Signature-scoped sweep of orphaned test data (issue #629) — unconditional (not
# gated behind --cleanup, unlike phase 10's dry-run report below), so leftovers from a
# PREVIOUS killed run are cleared before this run adds its own. Deletes Tier A
# (unambiguous-signature) candidates only; escape hatch: OT_SKIP_TEST_DATA_SWEEP=1.
# Registers this run as a live testrun marker first, so anything IT creates is
# protected by the same liveness cutoff that protects any other concurrently-running
# suite's data.
source "$PROJECT_ROOT/scripts/test/testrun-registry.sh"
testrun_begin
# ...and again at the END (issue #1195), from an EXIT trap so a failed phase, a `set -e` abort
# or Ctrl-C still sweeps. It never changes this script's exit code. The same trap removes
# RUN_SCRATCH, where run_phase_watching_skips keeps its per-phase output (a bare `mktemp`
# there leaked one /tmp file per interrupted phase).
RUN_SCRATCH="$(mktemp -d -t ot-integration-scratch.XXXXXX)"
_rit_remove_scratch() { rm -rf -- "$RUN_SCRATCH"; }
# shellcheck source=scripts/lib/test-data-sweep.sh
source "$PROJECT_ROOT/scripts/lib/test-data-sweep.sh"
tds_sweep_at_exit "$VENV_PY" "$PROJECT_ROOT" _rit_remove_scratch
if [ "${OT_SKIP_TEST_DATA_SWEEP:-}" = "1" ]; then
    echo -e "${YELLOW}--- Test-data sweep: skipped (OT_SKIP_TEST_DATA_SWEEP=1) ---${NC}\n"
elif [ "${OT_TEST_DATA_SWEEP_AT_ENTRY:-}" = "parent" ]; then
    # SW1: a wrapper (run-dev-tests.sh) already swept once before its first phase.
    echo -e "${YELLOW}--- Test-data sweep (start): done by the wrapping script ---${NC}\n"
else
    run_phase "Test-data sweep (Tier A)" \
        "$VENV_PY" "$PROJECT_ROOT/scripts/dev/cleanup-test-data.py" --execute-unambiguous
fi

# 0b. Engine readiness, residency and role probe (scripts/engine/engine-smoke.sh) - BEFORE any phase
# that needs the stack, and it ABORTS the run on failure. The engine is a separate container
# running a Rust binary, so no pytest module can inspect it: readiness, verified model sets,
# device-memory residency and, since 2026-12, a real call to every served role (embeddings,
# rerank, toxicity, PII, transcribe+diarize through the app's own client code) are only
# observable from outside. One engine was "ready" while /v1/embeddings answered 503 and
# the toxicity models were not served; the integration phase then waited 900 s per test for
# search chunks. A broken engine now fails here in about a minute, naming the role.
# The engine is part of EVERY stack (v0.8.0), so exit 4 (no engine or backend container, or a
# GPU profile nvidia-smi cannot confirm) is a FAILURE of this pre-merge gate, never a skip.
# A wrapper that already ran it (run-dev-tests.sh, which aborts on a failure too) says so.
echo -e "${BLUE}--- engine readiness, residency and role probe ---${NC}"
phase_clock_start
engine_smoke_rc=0
if [ "${OT_ENGINE_SMOKE_AT_ENTRY:-}" = "parent" ]; then
    echo "done by the wrapping script"
else
    bash "$PROJECT_ROOT/scripts/engine/engine-smoke.sh" || engine_smoke_rc=$?
fi
phase_clock_end
if ((engine_smoke_rc == 0)); then
    echo -e "${GREEN}✓ engine readiness, residency and role probe passed${NC}\n"
else
    echo -e "${RED}✗ engine readiness, residency and role probe FAILED (engine-smoke.sh exit ${engine_smoke_rc}); aborting before the suites that need the stack${NC}"
    echo -e "${RED}Failed phases:${NC}"
    echo -e "  ${RED}✗ engine readiness, residency and role probe${NC}"
    exit 1
fi

if ! $OVERLAY_ONLY; then
    # 1. The main suite (default config: -n auto, -m 'not integration and not gpu')
    #
    # `host_venv_only` tests need a package the gate image deliberately lacks (transformers for the paper
    # scorer's normaliser), so the CONTAINER runtime deselects them, visibly, like `multi_gpu` below, and
    # keeps pyproject's default expression otherwise. The host venv and CI run them.
    UNIT_SELECTION=()
    if [ "$PYTEST_RUNTIME" = container ]; then
        UNIT_SELECTION=(-m "not integration and not gpu and not host_venv_only")
        echo -e "${YELLOW}host_venv_only tests DESELECTED in the container runtime (they need a package the gate image does not carry)${NC}"
    fi

    # ⚠️ `run_phase_watching_skips`, not `run_phase`. This is 13,622 of the gate's ~14,200 tests and
    # it had NO skip ceiling at all, so a stack outage that made thousands of suites skip still
    # printed `✓ Unit/API suite passed` and exited 0. It is also the phase whose `-rs` output is the
    # only attribution any of those skips has.
    # OT_TEST_PREBUILD_SEEDS=1: the stack's database is migrated, so the xdist controller builds the
    # shared plan world while the workers collect (tests/fixtures/seed_cache.py pytest_sessionstart;
    # plan setup went 80.7 s to 25.2 s in the host wave). Only this phase: FIPS builds no plan world.
    run_phase_watching_skips "Unit/API suite" "$UNIT_SKIP_CEILING" \
        "${UNIT_ENV[@]}" OT_TEST_PREBUILD_SEEDS=1 "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" tests/ "${UNIT_SELECTION[@]}" "${COV_ARGS[@]}" "${SKIP_REASONS[@]}" \
        --junitxml="$GATE_ARTIFACT_DIR/unit.xml"

    # 2. The security suites again, this time under FIPS_MODE=true.
    #
    # ONE pass, not two. `FIPS_MODE` is read at import by app/core/config.py, so "these suites behave
    # the same in both FIPS modes" is a real claim — but phase 1 above IS the FIPS-off half of it,
    # since these files carry no gate and are ordinary members of tests/. The separate FIPS-off phase
    # that used to sit here re-executed 394 tests phase 1 had already run (proved by node-id diff of
    # the two junit artifacts: 0 of 394 absent from unit.xml) under `env` variables no test reads.
    run_phase_watching_skips "Security suites (FIPS_MODE=true)" "$FIPS_SKIP_CEILING" \
        "${UNIT_ENV[@]}" FIPS_MODE=true "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" "${FIPS_MODE_SUITES[@]}" -o addopts="" -n auto --dist loadgroup -q --tb=short \
        "${SKIP_REASONS[@]}" --junitxml="$GATE_ARTIFACT_DIR/gated-fips-on.xml"
fi

# 3. Integration-marked tests (need the live stack)
#
# Collected from the paths that hold them, not all of tests/: there are 20 such tests and
# sweeping the 5,200-test tree to find them cost ~23 s of pure collection. Deliberately still
# SERIAL — `-o addopts=""` drops the inherited `-n auto`, which is correct here because these
# talk to the live stack and share its state (uploads, reprocessing, mirror state); running
# them concurrently would make them interfere rather than faster.
#
# ⚠️ `-n <N> --dist loadfile` over the WHOLE selection was evaluated and REJECTED; the shape that
# works (the split this paragraph asks for) is now built, see "Split in two (I1)" below. Three
# things were checked before concluding that, so a future attempt starts from facts:
#   * `--dist loadfile` IS the right distribution here if anyone tries again — every
#     container-provisioning fixture in this selection is module- or session-scoped, and both
#     `xdist_group` marks in it (`tests/api/test_selective_reprocess.py`,
#     `test_lite_mode_mocked_providers.py`) are MODULE-level `pytestmark`, which keeping a file
#     on one worker already satisfies. There are zero `ddl_exclusive` tests in this selection,
#     so the advisory-lock barrier is not a factor either.
#   * The blocker is not the container suites — those are self-contained throwaways and are
#     trivially parallel-safe. It is the LIVE-STACK modules, and it has a name:
#     `test_fusion_strategy_switch.py::test_nothing_in_this_module_wrote_to_the_index` reads
#     `indices.stats(transcript_chunks)["_all"]["total"]["indexing"]["index_total"]` before and
#     after a search and asserts it is UNCHANGED. That is a cluster-wide counter for an index
#     that eight other selected modules write to (`test_rename_propagation_chunks`,
#     `test_chunk_pruning_opensearch`, `test_digest_plane_opensearch`, `test_corpus_injection_e2e`,
#     `test_corpus_injection_synthetic_e2e`, `test_reindex_on_mutation_666`,
#     `test_speaker_rename_service_chunks`, `test_speaker_label_index_drift`). Any overlap makes
#     it fail for a reason that is not about the code — a flaky gate, which is worse than a slow
#     one. `test_redaction_pipeline.py` and `test_lite_mode_mocked_providers.py` are a second,
#     independent instance: both mutate global `SystemSettings` that other modules read.
#   * So the phase's cost and the phase's interference risk sit in DIFFERENT modules. If this
#     is revisited, the shape that works is splitting the selection — the throwaway-container
#     suites in parallel, the live-stack suites serial — not turning `-n` on over the whole
#     thing. That costs a second file list here, which this repo has been bitten by before
#     (see the `--e2e-smoke` note further down), so it needs a guard, not just a flag.
#
# The waste that WAS removable here was per-test container provisioning, and it was removed in
# the suites themselves rather than in this script: see `tests/integration/conftest.py` and
# `tests/unit/test_{throwaway_pg_sharing,integration_container_sharing}.py`.
#
# The narrowing is guarded: tests/unit/tooling/test_gate_phase_coverage.py fails if an
# `integration`-marked test appears outside these paths, so one added elsewhere cannot go
# silently unrun the way `gpu` did before #297 (issue #431).
#
# `--timeout` is restated explicitly because `-o addopts=""` drops pyproject's `--timeout=300`
# along with `-n auto`. Without it NOTHING bounds a stuck test: these poll the live stack, so a
# stage that never settles hangs the phase indefinitely rather than failing it (issue #493).
# The value is deliberately generous — a real reprocess of a long recording is legitimately
# minutes — the point is that a ceiling exists at all.
# ⚠️ A mass-SKIPPED phase must not read as a passed phase (issue #491 follow-up).
#
# `SKIP_S3` / `SKIP_OPENSEARCH` are set by the root conftest from a TCP probe, so with
# either service down the tests that need it SKIP rather than fail — and pytest exits
# **0**. Measured on this gate:
#
#     stack up    101 passed,  3 skipped   exit 0   ✓ "passed"
#     stack down   34 passed, 71 skipped   exit 0   ✓ "passed"
#
# Identical verdict, 67 fewer tests actually executed. That is the documented
# silent-skip trap, and it sat directly under the evidence for #400/#435 and
# #405/#432 — the only tests that exercise real OpenSearch semantics for either.
#
# Two guards, because either alone is insufficient: the ports can be open while a
# suite has quietly started skipping for some other reason.
if [ ${#STACK_INCOMPLETE[@]} -gt 0 ]; then
    echo -e "${BLUE}--- Integration-marked tests ---${NC}"
    echo -e "${YELLOW}⊘ Integration-marked tests NOT MEASURED — proves nothing, not counted as a pass${NC}"
    echo -e "  ${STACK_INCOMPLETE[*]} unreachable, so every test needing them would SKIP and"
    echo -e "  the phase would still exit 0. Start the full stack: ${YELLOW}./opentr.sh start dev${NC}\n"
    SKIPPED_PHASES+=("Integration-marked tests")
else
    # -m integration is one of only two selections (with -m gpu below) that the CUDA
    # device guard (issue #719, tests/conftest.py's pytest_configure) leaves un-blinded:
    # two files under tests/integration/ carry BOTH `integration` and `gpu` markers
    # (test_gpu_scale_smoke_live.py and its siblings), so this phase
    # legitimately needs real device visibility and must stay in that set.
    # The ceiling is a required argument for EVERY phase, including this one, whose number
    # used to be the dispatcher's silent fallback. An implicit ceiling is invisible at the
    # call site, and "no prefix means the integration number" is exactly the coupling that had
    # to be broken the moment the GPU phase needed a different one.
    # --- BEGIN integration-env ---
    INTEGRATION_ENV=()
    # The hybrid integration modules (completeness, total-stable, semantic recall, fusion) embed their
    # throwaway corpus and their queries with the provider the app uses in production: the engine's
    # /v1/embeddings (SEARCH_EMBEDDING_PROVIDER=remote). Nothing is exported for them here, and
    # there is no ML Commons model id to resolve; a stack whose engine does not embed makes those
    # tests FAIL with the reason (tests/fixtures/search_embedder.py), they never skip.
    # The synonyms refresh test writes the directory the stack's OpenSearch reads (lib below).
    _syn_env="$(gate_synonyms_env)"
    [ -z "$_syn_env" ] || {
        [ "${#INTEGRATION_ENV[@]}" -gt 0 ] || INTEGRATION_ENV=(env)
        INTEGRATION_ENV+=("$_syn_env")
    }
    # --- END integration-env ---
    # Split in two (I1): the throwaway-container modules run concurrently with the live-stack
    # ones. The first lane is `-n 4 --dist loadfile` (a module stays on one worker, which its
    # module-scoped container fixtures and module-level xdist_group marks need), at nice 10 so it
    # cannot starve the timing-sensitive live lane. The live lane is the previous command plus one
    # `--ignore` per self-contained module, DERIVED from the same array, so a module is in exactly
    # one lane and a new integration module is live (serial) by default. The list is
    # backend/tests/integration/self_contained.txt. Both guards are unit
    # tests: test_integration_split_is_a_partition (ids: serial + parallel == unsplit, disjoint)
    # and test_self_contained_integration_modules_touch_no_live_stack (AST). Never add the
    # interfering modules named in the long comment above.
    mapfile -t INTEGRATION_SELF_CONTAINED < <(grep -Ev '^[[:space:]]*(#|$)' "$PROJECT_ROOT/backend/tests/integration/self_contained.txt")
    # An empty array would hand pytest no path, and pytest would then run all of `testpaths`.
    ((${#INTEGRATION_SELF_CONTAINED[@]})) || {
        echo "self_contained.txt lists no module (harness failure)" >&2; exit 70
    }
    INTEGRATION_LIVE_IGNORES=()
    for _sc in "${INTEGRATION_SELF_CONTAINED[@]}"; do
        INTEGRATION_LIVE_IGNORES+=("--ignore=$_sc")
    done
    # A subshell loses array appends, so the lane reports through files and its output is
    # printed after `wait` rather than interleaved with the live lane's stream.
    SC_DIR="$RUN_SCRATCH/self-contained"
    mkdir -p "$SC_DIR"
    SC_PID=""
    # No self-contained module carries `overlay_gated` (they start no overlay), so the lane would
    # collect nothing and exit 5 under --overlay-only.
    if ! $OVERLAY_ONLY; then
        (
            FAILED_PHASES=()
            SKIPPED_PHASES=()
            run_phase_watching_skips "Integration-marked tests (self-contained)" "$INTEGRATION_SKIP_CEILING" \
                nice -n 10 "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" "${INTEGRATION_SELF_CONTAINED[@]}" \
                -o addopts="" -n 4 --dist loadfile -m "$INTEGRATION_SELECTION" -q --tb=short --strict-markers \
                --timeout="${INTEGRATION_TEST_TIMEOUT:-900}" \
                "${SKIP_REASONS[@]}" "${DURATIONS[@]}" --junitxml="$GATE_ARTIFACT_DIR/integration-self-contained.xml"
            printf '%s\n' "${FAILED_PHASES[@]}" >"$SC_DIR/failed"
            printf '%s\n' "${SKIPPED_PHASES[@]}" >"$SC_DIR/skipped"
        ) >"$SC_DIR/out" 2>&1 &
        SC_PID=$!
    fi
    # T4: stack-independent tail beside the live lane (bash `wait` joins it below).
    T4_DIR="$RUN_SCRATCH/t4"
    mkdir -p "$T4_DIR"
    if ! $OVERLAY_ONLY; then
        (
            renice -n 10 -p "$BASHPID" >/dev/null 2>&1 || true
            FAILED_PHASES=()
            SKIPPED_PHASES=()
            t4_stack_independent_phases
            printf '%s\n' "${FAILED_PHASES[@]}" >"$T4_DIR/failed"
            printf '%s\n' "${SKIPPED_PHASES[@]}" >"$T4_DIR/skipped"
        ) >"$T4_DIR/out" 2>&1 &
        T4_PID=$!
    fi
    run_phase_watching_skips "Integration-marked tests" "$INTEGRATION_SKIP_CEILING" \
        "${REDIS_ENV[@]}" "${ENGINE_ENV[@]}" "${INTEGRATION_ENV[@]}" "${GPU_ENV[@]}" "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" tests/integration/ tests/api/test_selective_reprocess.py tests/eval/ \
        "${INTEGRATION_LIVE_IGNORES[@]}" \
        -o addopts="" -m "$INTEGRATION_SELECTION" -q --tb=short --strict-markers \
        --timeout="${INTEGRATION_TEST_TIMEOUT:-900}" \
        "${SKIP_REASONS[@]}" "${DURATIONS[@]}" --junitxml="$GATE_ARTIFACT_DIR/integration.xml"
    if [ -n "$T4_PID" ]; then
        wait "$T4_PID" || true
        cat "$T4_DIR/out"
        if [ ! -f "$T4_DIR/failed" ]; then
            FAILED_PHASES+=("Stack-independent tail (no result)")
        else
            while IFS= read -r _l; do [ -n "$_l" ] && FAILED_PHASES+=("$_l"); done <"$T4_DIR/failed" || true
            while IFS= read -r _l; do [ -n "$_l" ] && SKIPPED_PHASES+=("$_l"); done <"$T4_DIR/skipped" || true
        fi
    fi
    [ -n "$SC_PID" ] && wait "$SC_PID" || true
    [ -n "$SC_PID" ] && cat "$SC_DIR/out"
    # An absent result file means the lane died before reporting: that is a failure, never a pass.
    if [ -z "$SC_PID" ]; then
        :
    elif [ ! -f "$SC_DIR/failed" ]; then
        FAILED_PHASES+=("Integration-marked tests (self-contained) (no result)")
    else
        while IFS= read -r _l; do [ -n "$_l" ] && FAILED_PHASES+=("$_l"); done <"$SC_DIR/failed" || true
        while IFS= read -r _l; do [ -n "$_l" ] && SKIPPED_PHASES+=("$_l"); done <"$SC_DIR/skipped" || true
    fi
fi

if ! $OVERLAY_ONLY; then
    # T4 above runs the stack-independent tail beside the live lane; with an incomplete stack or no
    # live lane it runs here instead, so the phases always run.
    if [ -z "$T4_PID" ]; then
        t4_stack_independent_phases
    fi

    # 3b. The venv this gate runs in must install what the image ships (#492).
    #
    # Every requirements file is exactly pinned, so the venv and the container are two
    # installs of the same text and should agree. When they did not — 120 packages apart,
    # 18 at a MAJOR version — this gate spent its whole runtime validating a program that
    # was not the one shipping, which is how the NLTK `pathsec` breakage reached production
    # green.
    #
    # Checked HERE rather than in CI because it needs the running container to compare
    # against, which this gate already requires. Read-only; it never modifies either side.

    # 4. GPU-marked tests. Deselected from the fast suite and from CI (both CPU-only), so
    # this gate is the ONLY place they run — they were silently ungated before #297.
    # Each module still carries its own runtime skip guard, so this is a no-op on a
    # machine without CUDA; pass --skip-gpu to drop the phase entirely.
    #
    # `-o addopts="" -m gpu` is the other selection (with -m integration above) that the
    # CUDA device guard (issue #719) leaves un-blinded — CUDA_VISIBLE_DEVICES is left as
    # inherited rather than forced to -1, because `-m gpu` satisfies
    # tests/conftest.py's `_selection_may_run_gpu_tests`. Running this phase's pytest
    # invocation with a DIFFERENT -m expression that happens not to select `gpu` would
    # make every gpu test in it error with `cuda-device-guard` instead of running.
    #
    # The engine's own real-GPU diarization tests (cargo, not pytest) have their own entry point —
    # see the pointer printed below.
    if $RUN_GPU; then
        # Collected from the paths that hold `gpu`-marked tests, not all of tests/ — the same
        # narrowing (and the same guard) the integration phase above already has. `-m gpu` over
        # the whole tree paid a full-tree collection to find tests in 12 files, and
        # tests/unit/tooling/test_gate_phase_coverage.py now fails if a `gpu`-marked test appears outside
        # these paths, so one added elsewhere cannot go silently unrun the way `gpu` itself did
        # before #297.
        run_phase_watching_skips "GPU-marked tests" "$GPU_SKIP_CEILING" \
            "${REDIS_ENV[@]}" "${ENGINE_ENV[@]}" "${GPU_ENV[@]}" "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" tests/integration/ tests/unit/tooling/test_cuda_device_guard.py \
            -o addopts="" -m "$GPU_SELECTION" -q --tb=short --strict-markers \
            --timeout="${GPU_TEST_TIMEOUT:-1800}" \
            "${SKIP_REASONS[@]}" "${DURATIONS[@]}" --junitxml="$GATE_ARTIFACT_DIR/gpu.xml"

        echo -e "${YELLOW}NOTE: the engine's real-GPU diarization tests are cargo tests, not part of the${NC}"
        echo -e "${YELLOW}      phase above. Run them with:${NC}"
        echo -e "${YELLOW}        ./scripts/test/run-diarization-gpu-tests.sh${NC}"
    else
        echo -e "${YELLOW}Skipping GPU-marked tests (--skip-gpu).${NC}"
    fi

    # 5. Model-vs-schema drift. Needs the live migrated DB, so it is env-gated like the security
    # suites — and until now that gate was set in exactly ONE place (the release pipeline's
    # `schema-drift` criterion, at severity `warn`), meaning the check never ran pre-merge at all.
    # A model or column that exists on one side only raises at runtime; catching it after the
    # release candidate is built is too late.
    #
    # Its three tests spawn ./scripts/guards/check-schema-drift.py, which resolves the DB from the repo
    # root, so this phase runs from anywhere the rest of the gate does.
    #
    # ⚠️ `-rs` and a ceiling of 0, both missing until now. This phase SETS the very variable that
    # unblocks its three tests, so a skip here does not mean "not applicable" — it means the gate
    # this phase exists to close has quietly stopped opening, which is exactly the state it was
    # already in for months. Without `-rs` the skip would also have had no recorded reason: the
    # `-o addopts=""` drops pyproject's flags, and this phase never restored them.
    run_phase_watching_skips "Model-vs-schema drift" "$SCHEMA_DRIFT_SKIP_CEILING" \
        env RUN_SCHEMA_DRIFT_TESTS=true "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" tests/unit/tooling/test_schema_drift.py \
        -o addopts="" -q --tb=short "${SKIP_REASONS[@]}"

# 5b. DB session lifetime. A session held across slow non-DB work keeps a transaction open,
# and a plain SELECT holds ACCESS SHARE for its life — so it queues ALTER TABLE (an Alembic
# upgrade hanging mid-release), pins the VACUUM horizon on transcript_segment, and burns a
# pool connection. Measured live twice in one day on two workers: 48 min and 1h26m
# idle-in-transaction, found only because the DDL tests started failing with LockNotAvailable.
#
# Static and fast (no stack, no DB) — it is a phase here as well as a pre-commit hook because
# pre-commit only fires on the files a commit touches, and this rule is about a shape that
# spreads by passing `db` into a callee, i.e. across files a given commit may not include.

# 6. Collection determinism. Two independent processes must collect the SAME test ids.
#
# This exists because a single parametrize argument built from `uuid4()` at import time made
# the ENTIRE suite fail collection: xdist runs one import per worker, each got a different
# id, and xdist aborted with "Different tests were collected between gw1 and gw0" — every
# worker, zero tests run. It passed when its own file was run alone, which is exactly how it
# reached the shared suite.
#
# Tests the property directly rather than blocklisting the causes, so it also catches
# collection that varies with time, locale, filesystem order or a stray environment read.
# Lives here rather than in the fast suite: two full collections cost ~30 s, and this branch
# spent a lot of effort getting that suite down to ~2 min.
# ⚠️ TWO PROCESSES, run in PARALLEL. Keeping them as two separate processes IS the
# measurement — collapsing them into one collection compared against itself would prove
# nothing. But they are independent, so running them one after the other only doubled the wall
# clock: measured 78.3 s serial for a single collection of 39.3 s.

# 7. Mutation ratchet — cheap, and it reads results the operator already produced.
#
# Does NOT run mutmut (that is 30-90 minutes per module and stays opt-in). It compares the
# LAST run's survivor count for each module against scripts/test/mutation-baselines.tsv and fails
# if a count rose or a module's test-selection coverage fell. Modules with no prior run are
# skipped, so this never blocks a gate on a benchmark nobody asked for — but they are now
# NAMED, and a run that measured nothing exits 4 and reports "NOT MEASURED" instead of
# "passed". It previously exited 0 in silence, so a gate with no evidence at all was
# indistinguishable in the output from a clean six-module ratchet.
#
# The ratchet exists because "kill every mutant" is not finishable: lockout's 149 survivors
# include 77 log-string edits no caller can observe. Down is progress, up is a regression, and
# that is a gate you can actually pass.
fi

# 8. Optional: corpus-dependent search relevance harness
#
# Same treatment as the drift phase: this one sets RUN_SEARCH_QUALITY_TESTS itself, so a skip is
# the gate failing to open, not a legitimate abstention. `-rs` was missing here too.
if $SEARCH_QUALITY; then
    run_phase_watching_skips "Search quality harness (corpus-dependent)" \
        "$SEARCH_QUALITY_SKIP_CEILING" \
        env RUN_SEARCH_QUALITY_TESTS=true "$PYTEST_PY" -m pytest "${NO_SELECT[@]}" tests/api/test_search_quality.py \
        -o addopts="" -q --tb=short "${SKIP_REASONS[@]}"
fi

# 9. Optional: browser smoke tests against the live stack.
#
# Through scripts/test/e2e/run-e2e-smoke.sh rather than a bare pytest, for two reasons that are
# really one: this file listed the same four e2e files as that script, so the list had two
# homes and could drift — and because the gate bypassed run-e2e.sh, it also bypassed
# `resolve_phase`, the workers, and the stack preflight. Notably, the gate's own bypass is
# WHY nobody noticed that run-e2e-smoke.sh always exited non-zero (its phase 2 collects no
# `visual` test, exits 5, and only resolve_phase forgives that) — see run-e2e.sh's comment.
# Running the smoke the way a developer runs it is the point of a smoke phase.
if $E2E_SMOKE; then
    run_phase "E2E smoke (browser)" "${REDIS_ENV[@]}" "$SCRIPT_DIR/e2e/run-e2e-smoke.sh"
fi

# 10. Optional: orphaned test-user report (dry run — pass --execute manually to apply)
if $CLEANUP; then
    echo -e "${BLUE}--- Orphaned test users (dry run) ---${NC}"
    "$VENV_PY" "$PROJECT_ROOT/scripts/dev/cleanup-test-users.py" || true
    echo ""
fi

# --- Summary -----------------------------------------------------------------
echo -e "${BLUE}========================================${NC}"
if [ ${#FAILED_PHASES[@]} -eq 0 ]; then
    # "All selected phases passed" must not absorb a phase that verified nothing. Naming the
    # NOT MEASURED phases here is the difference between a gate and a green light.
    if ((${#SKIPPED_PHASES[@]} > 0)); then
        echo -e "${YELLOW}Phases that PASSED NOTHING (not measured — no evidence available):${NC}"
        for phase in "${SKIPPED_PHASES[@]}"; do echo -e "  ${YELLOW}⊘ $phase${NC}"; done
        echo -e "${GREEN}All other selected phases passed.${NC}"
        # ⚠️ EXIT 4, not 0. A NOT MEASURED phase is not a pass, and for three months this
        # script said so in its own output and then exited 0 anyway — so run-dev-tests.sh
        # recorded the backend phase PASS and scripts/release/60-test.sh recorded
        # `integration-gate pass` for a release, on a run where the largest phase (733 s,
        # 21 skips) had explicitly declined to be counted. Printing a warning nobody's exit
        # code reads is the same as not printing it.
        #
        # 4 is this script's existing NOT-MEASURED code (run_phase, above), so callers that
        # already distinguish it need no change; those that do not now see non-zero, which is
        # the conservative direction.
        echo -e "${YELLOW}Exiting 4 (NOT MEASURED) — not a failure, and not a pass.${NC}"
        exit 4
    fi
    echo -e "${GREEN}All selected phases passed.${NC}"
    exit 0
else
    echo -e "${RED}Failed phases:${NC}"
    for phase in "${FAILED_PHASES[@]}"; do echo -e "  ${RED}✗ $phase${NC}"; done
    if ((${#SKIPPED_PHASES[@]} > 0)); then
        echo -e "${YELLOW}Not measured:${NC}"
        for phase in "${SKIPPED_PHASES[@]}"; do echo -e "  ${YELLOW}⊘ $phase${NC}"; done
    fi
    exit 1
fi
