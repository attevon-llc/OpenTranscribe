#!/bin/bash
# shellcheck disable=SC2329 # _rdt_exit_cleanup is passed by name as an exit callback, which ShellCheck cannot follow
#
# scripts/test/run-dev-tests.sh — chained local dev-cycle test runner, one command, one report.
#
# NOT the same job as scripts/test/test-matrix.sh. This is the quick "does my current branch
# work" check (backend suite + e2e + frontend, current dev stack, minutes not hours).
# test-matrix.sh is the exhaustive deployment-mode REHEARSAL (dev/prod/lite/PKI/GPU-scale/
# fresh-install/upgrade, stages 1-4, up to hours) — run that before cutting a release, run
# this one constantly during normal development.
#
# THIS SCRIPT OWNS NO TEST LOGIC OF ITS OWN — same convention as scripts/test/test-matrix.sh.
# Every phase wraps an existing script:
#   backend  -> scripts/test/run-integration-tests.sh
#   e2e      -> scripts/test/e2e/run-e2e.sh (or run-e2e-smoke.sh for --fast)
#   frontend -> scripts/dev/frontend-check.sh --no-claude --check-only
#
# If a phase needs new behaviour, the behaviour belongs in the wrapped script, not here.
#
# Usage:
#   scripts/test/run-dev-tests.sh --full                    # backend gate + full e2e + frontend
#   scripts/test/run-dev-tests.sh --fast                     # backend gate (--e2e-smoke) + frontend
#   scripts/test/run-dev-tests.sh --backend-only
#   scripts/test/run-dev-tests.sh --e2e-only
#   scripts/test/run-dev-tests.sh --frontend-only
#   scripts/test/run-dev-tests.sh --full --all-overlays      # + watch + mock-asr overlays too
#   scripts/test/run-dev-tests.sh --full --with-gpu-scale    # + multi-GPU worker topology (auto-skips
#                                                        #   on a single-project-GPU host)
#   scripts/test/run-dev-tests.sh --full --fresh NAME        # test the otfresh-NAME stack (or --project P);
#                                                        #   default: COMPOSE_PROJECT_NAME / the live one
#   scripts/test/run-dev-tests.sh --full --artifacts DIR     # keep the report, junit XML, coverage and logs
#                                                        #   in DIR instead of /tmp (OT_ARTIFACTS_DIR)
#   scripts/test/run-dev-tests.sh --full --no-overlays       # assume the stack is already configured
#   scripts/test/run-dev-tests.sh --full --list-overlays     # print the resolved overlay set, start nothing
#   scripts/test/run-dev-tests.sh --e2e-release --print-overlay-flags  # ONLY the --with-<x> words this run
#                                                        #   needs, one line on stdout; starts nothing
#   scripts/test/run-dev-tests.sh --full --dry-run           # + the exact opentr.sh command, start nothing
#   scripts/test/run-dev-tests.sh --with-gpu-diarization     # + the engine's real-GPU diarization
#                                                        #   tests (run-diarization-gpu-tests.sh);
#                                                        #   cargo builds, several minutes
#   scripts/test/run-dev-tests.sh --with-mutation-tests      # + a single-module mutation-testing run
#                                                        #   (default: spans, ~1-3 min; override
#                                                        #   with MUTATION_TEST_MODULE=<module>)
#   scripts/test/run-dev-tests.sh --with-pipeline-smoke      # + the real upload->ASR/diarize->
#                                                        #   search->chat live smoke test, against
#                                                        #   a real local LLM (--with-llm-test);
#                                                        #   several minutes, needs a visible GPU
#   scripts/test/run-dev-tests.sh --with-summary-eval        # + a one-meeting-per-arm wiring/sanity run of the
#                                                        #   summary quality harness (run-summary-eval.sh
#                                                        #   --inputs smoke) against a real local LLM;
#                                                        #   ~10 min, needs a visible GPU; NOT a gate verdict
#
# Mode flags (--full/--fast/--backend-only/--e2e-only/--frontend-only) are composable — pass more
# than one to union their phases. --fast additionally selects the e2e-smoke subset unless
# --e2e-only is also given, in which case the full e2e suite runs. --with-gpu-diarization,
# --with-mutation-tests, --with-pipeline-smoke and --with-summary-eval are STRICT opt-in: never
# included by --full/--fast, and each also counts as a phase selector on its own (so a bare
# `--with-pipeline-smoke` is a valid invocation).
#
# Requires: ./opentr.sh start dev (live stack up) for any phase but --frontend-only.
#
# Exit codes (matches scripts/release/release.sh / scripts/test/test-matrix.sh):
#   0 pass · 1 gate failed · 2 misuse · 3 precondition unmet · 5 NOT MEASURED · 70 harness failed
# 70 is sysexits EX_SOFTWARE, the code run-backend-tests.sh uses: a phase's own machinery failed and
# no test is recorded as failed. A failed test (1) outranks it; it outranks NOT MEASURED (5).
# 5, not 4: under the standard contract 4 already means operator abort — see EXIT_NOT_MEASURED.

# shellcheck disable=SC2034 # VENV_PY, AUTH_CONFIG_CLI and ALL_OVERLAYS are read by the sourced lib/dev-test-overlays.sh
# VENV_PY, AUTH_CONFIG_CLI, and ALL_OVERLAYS below are consumed by scripts/lib/dev-test-overlays.sh,
# sourced further down -- the pre-commit shellcheck hook runs without -x, so it never follows the
# `source` line to see the real usage despite the `# shellcheck source=` directive there (that
# directive only helps a manual `shellcheck -x` run / editor tooling, not this hook's fixed args).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# shellcheck source=scripts/lib/no-selection.sh
source "$REPO_ROOT/scripts/lib/no-selection.sh"
refuse_selection_flags "$@"
cd "$REPO_ROOT" || exit 1

EXIT_GATE=1
EXIT_MISUSE=2
EXIT_PRECONDITION=3
# A phase that verified nothing is neither a pass nor a failure, and must not be absorbed into
# either. ⚠️ **5, not 4** — matching scripts/test/test-matrix.sh:46's own EXIT_NOT_MEASURED, not
# run-integration-tests.sh's internal 4. In the repo-wide "standard" exit contract (release.sh,
# and test-matrix.sh's leg contract, which is what runs THIS script as leg 2a) 4 already means
# **operator abort**, so returning 4 here would have made a not-measured backend phase report as
# `ABORT — the leg reported an operator abort`. run-integration-tests.sh can use 4 because it
# has no prompt and no abort path; this script is invoked under the standard contract and
# cannot. The translation happens at the boundary, in run_phase below.
EXIT_NOT_MEASURED=5
EXIT_HARNESS=70
# The code this script RECEIVES for the same verdict, which is a different number from the one
# it EMITS above. Both wrapped test scripts use 4: scripts/test/e2e/run-e2e.sh's own
# EXIT_NOT_MEASURED, and scripts/test/run-integration-tests.sh's summary block. Named rather than
# spelled inline at the comparison because there was previously nothing tying the three
# together — change run-e2e.sh's constant and a NOT MEASURED e2e phase would have rendered
# here as FAIL with every test green. backend/tests/unit/tooling/test_e2e_runner_skip_accounting.py
# parses all three and fails if they disagree.
PHASE_NOT_MEASURED_EXIT=4

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

# shellcheck source=scripts/lib/artifacts-dir.sh
source "$REPO_ROOT/scripts/lib/artifacts-dir.sh"
# REPORT_DIR and the phases' artifact dirs are decided after the arguments (--artifacts).
REPORT_DIR=""

VENV_PY="$REPO_ROOT/backend/venv/bin/python"
AUTH_CONFIG_CLI="$REPO_ROOT/scripts/test/dev-test-auth-config.py"

TARGET_ARGS=()
RUN_BACKEND=false
RUN_E2E=false
E2E_RELEASE=false
RUN_FRONTEND=false
E2E_SMOKE=false
E2E_ONLY_EXPLICIT=false
ALL_OVERLAYS=false
OVERLAY_ONLY=false
WITH_GPU_SCALE=false
NO_OVERLAYS=false
LIST_OVERLAYS=false
PRINT_OVERLAY_FLAGS=false
# The one stack start (setup_overlays) collects its flags here: overlays + these.
NEED_OVERLAY_SETUP=false
EXTRA_START_FLAGS=()
DRY_RUN=false
WITH_GPU_DIARIZATION=false
WITH_MUTATION_TESTS=false
MUTATION_TEST_MODULE="${MUTATION_TEST_MODULE:-spans}"
WITH_PIPELINE_SMOKE=false
WITH_SUMMARY_EVAL=false
# Passed straight through to run-integration-tests.sh. It exists so the full-test-matrix
# Cycle 2A leg can be run by ONE command that matches the doc's leg 1 exactly
# (`run-integration-tests.sh --coverage --search-quality --cleanup`) instead of the matrix
# calling run-integration-tests.sh separately and losing this script's overlay orchestration.
SEARCH_QUALITY=false
# Also passed straight through, and ADDITIVE — unlike --fast, which swaps --coverage FOR
# --e2e-smoke. The release gate has always asked run-integration-tests.sh for
# `--coverage --e2e-smoke` together, so delegating had to be able to
# reproduce that exact set rather than an approximation of it.
GATE_E2E_SMOKE=false

# `--no-coverage`: drop --coverage from the backend gate.
#
# NOT the default, and the measurement is why. Measured on this host, 13,558 tests, idle,
# same tree: without --cov **168.1 s**, with --cov **173.7 s** — the instrumentation costs
# **5.6 s**, about 3% of the unit phase and well under 1% of a --full run. That is inside the
# run-to-run noise this suite is documented to have (root CLAUDE.md records 21-28 s of
# same-config variation), so flipping the default would trade a report produced every run for
# a saving that cannot reliably be observed. The flag is for tight iteration on one phase.
NO_COVERAGE=false
HOST_VENV=false # --host-venv: backend pytest on backend/venv, not the stack's image

usage() {
    cat <<'EOF'
Usage:
  scripts/test/run-dev-tests.sh --full           backend gate + full e2e + frontend check
  scripts/test/run-dev-tests.sh --fast           backend gate (+e2e-smoke) + frontend check
  scripts/test/run-dev-tests.sh --backend-only   just scripts/test/run-integration-tests.sh
  scripts/test/run-dev-tests.sh --e2e-only       just the full e2e suite
  scripts/test/run-dev-tests.sh --e2e-release    just the release journeys (run-e2e-release.sh), with the
                      same overlays (mock-llm) the full e2e suite gets
  scripts/test/run-dev-tests.sh --frontend-only  just the frontend check

Mode flags are composable (pass more than one to union their phases).

Stack and evidence:
  --fresh NAME       test the isolated otfresh-NAME stack (opentr.sh start dev --fresh NAME): the
                      overlays start in that project, the auth config is reconciled there, and every
                      wrapped runner acts on it. A bare `--fresh` stack has NO overlays, so
                      run-e2e.sh and run-integration-tests.sh called directly on it skip every
                      overlay-gated test and report NOT MEASURED: gate it through this script.
  --project P        test the compose project P. Without --fresh/--project the stack is
                      COMPOSE_PROJECT_NAME, else the owner of an exported POSTGRES_PORT, else the
                      one live project.
  --artifacts DIR    keep the report, every phase's junit XML, coverage.xml, e2e traces and logs under
                      DIR (report/ backend/ e2e/ pipeline-smoke/) instead of /tmp, which is cleaned
                      mid-session. Also OT_ARTIFACTS_DIR; use one DIR per wave. An explicit
                      GATE_ARTIFACT_DIR or E2E_ARTIFACT_DIR still wins.
  The e2e phase runs with E2E_PIPELINE_VIEW=1 (the stack is checked to serve this checkout, which
  is what that opt-in asserts) unless you set it yourself.

  A wave on a throwaway stack, every gated test reachable:
    scripts/test/run-dev-tests.sh --full --fresh NAME --all-overlays --search-quality --artifacts DIR

  scripts/test/run-dev-tests.sh --overlay-only   ONLY the tests marked `overlay_gated` (backend
                      integration + e2e), with their overlays up. Standalone: it replaces the
                      mode flags rather than adding to them. For callers that already ran the
                      rest of the gate (the pre-release matrix after `release.sh test`).
                      --search-quality may be added; it is a corpus harness, not overlay-gated.

Overlay flags:
  --all-overlays     also bring up --with-watch / --with-mock-asr (needed for full
                      coverage but not for a bare --full)
  --with-gpu-scale    exercise the --gpu-scale multi-GPU worker topology; auto-skips
                      with a clear message when this project has fewer than 2 GPUs
                      configured (never auto-started under any other flag)
  --e2e-smoke         add run-integration-tests.sh's --e2e-smoke phase to the backend gate,
                      WITHOUT dropping --coverage the way --fast does. For the release gate,
                      which asks for both.
  --search-quality    add run-integration-tests.sh's --search-quality phase to the backend
                      gate (self-seeding 6-meeting corpus; several extra minutes). This is
                      what full-test-matrix.md's Cycle 2A leg 1 asks for, so the matrix can
                      run that leg through this script and keep its overlay orchestration
  --no-coverage       drop --coverage from the backend gate. Measured cost of coverage:
                      5.6 s of a 168 s unit phase (168.1 -> 173.7), inside this suite's
                      run-to-run noise — for tight iteration, not a default worth changing
  --host-venv         run the backend pytest phases on backend/venv (quick loop) instead
                      of inside the stack's backend image (the default)
  --no-overlays       escape hatch: assume the stack is already configured as desired,
                      skip all overlay auto-detection/starting/DB reconciliation
  --list-overlays     print the resolved overlay set and exit, start nothing
  --dry-run           print the resolved overlay set + the exact opentr.sh command that
                      would run, start nothing

Strict opt-in phases (never included by --full/--fast; each also counts as a phase
selector on its own):
  --with-gpu-diarization  the engine's real-GPU diarization tests
                          (run-diarization-gpu-tests.sh) — cargo builds, several
                          minutes, needs an idle GPU (never 0; ENGINE_GPU_DEVICE_ID,
                          default 1) and the provisioned speakrs models
  --with-mutation-tests   a single-module mutation-testing run (run-mutation-tests.sh
                          --module), default module "spans" (~1-3 min); override with
                          MUTATION_TEST_MODULE=<module>. Never --all (hours) through
                          this flag — run scripts/test/run-mutation-tests.sh --all by hand
                          for that.
  --with-pipeline-smoke   the ONLY test that pushes a real fixture through upload ->
                          real WhisperX/diarization -> search -> a real local LLM
                          chat answer, start to finish, and asserts on the result
                          (tests/e2e/test_full_pipeline_smoke.py). Brings up
                          --with-llm-test itself if not already running (a real
                          GPU-backed model on LLM_TEST_GPU_DEVICE_ID, default GPU 2
                          — several minutes to become healthy the first time it
                          needs to download) and stops it again on exit if this run
                          was the one that started it (a container --with-llm-test
                          was already running before this run is left alone).
  --with-summary-eval     the summary quality harness's wiring check: one tail-meeting
                          summary per arm (the current merge rules and your new ones)
                          through the real pipeline against the same --with-llm-test
                          model; fails if an arm was not applied or a summary is not
                          schema-valid. Shares --with-pipeline-smoke's bring-up. It
                          measures NO verdict (that is scripts/bench/run-summary-eval.sh) and is
                          NOT MEASURED until the new-rules arm file exists at
                          $SUMMARY_EVAL_WORK_DIR/arms/new.json (default work dir
                          ~/.cache/opentranscribe/summary-eval).

Report and per-phase logs are written to a fresh temp dir, printed at the end.
Requires the live dev stack up (./opentr.sh start dev) for any phase but
--frontend-only.
EOF
}

if [[ $# -eq 0 ]]; then
    usage
    exit "$EXIT_MISUSE"
fi

while [[ $# -gt 0 ]]; do
    case "$1" in
        --full)
            RUN_BACKEND=true
            RUN_E2E=true
            RUN_FRONTEND=true
            ;;
        --fast)
            RUN_BACKEND=true
            RUN_FRONTEND=true
            E2E_SMOKE=true
            ;;
        --backend-only) RUN_BACKEND=true ;;
        --e2e-only)
            RUN_E2E=true
            E2E_ONLY_EXPLICIT=true
            ;;
        --e2e-release)
            RUN_E2E=true
            E2E_RELEASE=true
            E2E_ONLY_EXPLICIT=true
            ;;
        --frontend-only) RUN_FRONTEND=true ;;
        --all-overlays) ALL_OVERLAYS=true ;;
        --overlay-only) OVERLAY_ONLY=true ;;
        --with-gpu-scale) WITH_GPU_SCALE=true ;;
        --search-quality) SEARCH_QUALITY=true ;;
        --e2e-smoke) GATE_E2E_SMOKE=true ;;
        --no-coverage) NO_COVERAGE=true ;;
        --host-venv) HOST_VENV=true ;;
        --no-overlays) NO_OVERLAYS=true ;;
        --list-overlays) LIST_OVERLAYS=true ;;
        --print-overlay-flags)
            LIST_OVERLAYS=true
            PRINT_OVERLAY_FLAGS=true
            ;;
        --dry-run) DRY_RUN=true ;;
        --with-gpu-diarization) WITH_GPU_DIARIZATION=true ;;
        --with-mutation-tests) WITH_MUTATION_TESTS=true ;;
        --with-pipeline-smoke) WITH_PIPELINE_SMOKE=true ;;
        --with-summary-eval) WITH_SUMMARY_EVAL=true ;;
        --artifacts)
            [[ $# -ge 2 && -n "$2" ]] || {
                echo -e "${RED}error:${NC} --artifacts needs a directory" >&2; exit "$EXIT_MISUSE"
            }
            artifacts_set_root "$2"; shift
            ;;
        --fresh | --project)
            [[ $# -ge 2 ]] || {
                echo -e "${RED}error:${NC} $1 needs a value" >&2; exit "$EXIT_MISUSE"
            }
            TARGET_ARGS=("$1" "$2"); shift
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            echo -e "${RED}error:${NC} unknown option: $1" >&2
            usage; exit "$EXIT_MISUSE"
            ;;
    esac
    shift
done

if $OVERLAY_ONLY; then
    if $RUN_BACKEND || $RUN_E2E || $RUN_FRONTEND; then
        echo -e "${RED}error:${NC} --overlay-only is standalone; it cannot be combined with" \
            "--full/--fast/--backend-only/--e2e-only/--frontend-only" >&2
        exit "$EXIT_MISUSE"
    fi
    RUN_BACKEND=true
    RUN_E2E=true
    ALL_OVERLAYS=true
    NO_COVERAGE=true
fi

# --e2e-only always wants the full suite, even under --fast's smoke default.
if $E2E_ONLY_EXPLICIT; then
    E2E_SMOKE=false
fi

if ! $RUN_BACKEND && ! $RUN_E2E && ! $RUN_FRONTEND && ! $WITH_GPU_DIARIZATION && ! $WITH_MUTATION_TESTS && ! $WITH_PIPELINE_SMOKE && ! $WITH_SUMMARY_EVAL; then
    if $LIST_OVERLAYS || $DRY_RUN; then
        echo -e "${YELLOW}==>${NC} no phase flag given — resolving overlays as if --full were passed"
        RUN_BACKEND=true
        RUN_E2E=true
        RUN_FRONTEND=true
    else
        echo -e "${RED}error:${NC} no phase selected" >&2
        usage
        exit "$EXIT_MISUSE"
    fi
fi

# Everything this run keeps goes under REPORT_DIR (or the --artifacts root): the phase logs, and
# the junit XML / coverage / traces of the backend and e2e runners, which used to land in the
# shared /tmp/ot-integration-gate and /tmp/ot-e2e-gate and be overwritten by the next run.
if [[ -n "${OT_ARTIFACTS_DIR:-}" ]]; then
    REPORT_DIR="$(artifacts_dir report)"
    mkdir -p "$REPORT_DIR"
else
    REPORT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/ot-run-dev-tests.XXXXXX")"
fi
export GATE_ARTIFACT_DIR="${GATE_ARTIFACT_DIR:-$(artifacts_dir backend "$REPORT_DIR/backend-xml")}"
# The e2e phases' own artifact dir; the phase that runs a different selection overrides it below.
E2E_DEFAULT_ARTIFACT_DIR="$(artifacts_dir e2e "$REPORT_DIR/e2e-xml")"
# The phase logs below are already in the report dir: the wrapped runners must not tee a second copy.
export OT_ARTIFACTS_LOGGED=1
# run-e2e.sh names this when a phase is NOT MEASURED, so it points here only when called directly.
export OT_DEV_TESTS_RUN=1

# Resolve the stack ONCE, before anything reads a project name or a port (see the lib).
# shellcheck source=scripts/lib/dev-test-stack.sh
source "$REPO_ROOT/scripts/lib/dev-test-stack.sh"
dev_tests_resolve_stack

# shellcheck source=scripts/lib/dev-test-overlays.sh
source "$REPO_ROOT/scripts/lib/dev-test-overlays.sh"
# Refuse an `otfresh-*` project that is not really isolated (live data attached) before any phase.
assert_fresh_stack_isolated

# ONE exit trap for everything this run must undo (dev-test-overlays.sh's own `trap
# teardown_overlays EXIT` is replaced here, and called from it): the end-of-run test-data
# sweep (issue #1195), the llm-test container if this run started it, then the overlays.
# The sweep is armed only once a phase that writes to the stack is about to run, so
# --dry-run / --list-overlays / a precondition failure never sweep. The wrapped scripts see
# OT_TEST_DATA_SWEEP_AT_EXIT=parent and leave the end sweep to this one, which runs after
# every phase rather than once per phase.
LLM_TEST_STARTED_BY_US=false
_rdt_exit_cleanup() {
    if $LLM_TEST_STARTED_BY_US; then
        echo -e "${YELLOW}==>${NC} llm-test-vllm: stopping it (this run started it)"
        local c
        c="$(overlay_container_name llm-test-vllm || true)"
        if [[ -n "$c" ]]; then docker stop "$c" >/dev/null 2>&1 || true; fi
        LLM_TEST_STARTED_BY_US=false
    fi
    teardown_overlays
}
# shellcheck source=scripts/lib/test-data-sweep.sh
source "$REPO_ROOT/scripts/lib/test-data-sweep.sh"
TDS_SWEEP_ENABLED=0
tds_own_end_sweep_for_children
tds_sweep_at_exit "$VENV_PY" "$REPO_ROOT" _rdt_exit_cleanup

# ---------------------------------------------------------------------------- --list-overlays
if $PRINT_OVERLAY_FLAGS; then
    # The ONE source of "which --with-* flags does this phase set need" for callers that start the
    # stack themselves (scripts/release/60-test.sh): stdout is ONLY the flag words, one line, so
    # the stack comes up with every overlay once and no later run-dev-tests.sh recreates it.
    # Diagnostics ("not needed on this deployment") go to stderr.
    resolve_needed_overlays >&2
    printf '%s\n' "$(for _f in ${OVERLAYS_NEEDED[@]+"${OVERLAYS_NEEDED[@]}"}; do printf -- '--with-%s ' "$_f"; done | sed 's/ $//')"
    exit 0
fi
if $LIST_OVERLAYS || $DRY_RUN; then
    resolve_needed_overlays
    if ! $NO_OVERLAYS && [[ ${#OVERLAYS_NEEDED[@]} -gt 0 ]]; then
        detect_overlay_state
    fi
    print_overlay_plan
    echo ""
    echo "  evidence directory: $REPORT_DIR (backend: $GATE_ARTIFACT_DIR, e2e: $E2E_DEFAULT_ARTIFACT_DIR)"
    if $WITH_GPU_SCALE; then
        echo ""
        echo "  --with-gpu-scale: project GPU count = $(project_gpu_count)" \
            "(distinct engine cards: ENGINE_GPU_DEVICE_IDS, else ENGINE_GPU_DEVICE_ID + GPU_SCALE_DEVICE_ID)"
    fi
    if $WITH_GPU_DIARIZATION; then
        echo ""
        echo "  --with-gpu-diarization: would run scripts/test/run-diarization-gpu-tests.sh"
    fi
    if $WITH_MUTATION_TESTS; then
        echo ""
        echo "  --with-mutation-tests: would run scripts/test/run-mutation-tests.sh --module $MUTATION_TEST_MODULE"
    fi
    if $WITH_PIPELINE_SMOKE; then
        echo ""
        echo "  --with-pipeline-smoke: would ensure --with-llm-test is up, then run" \
            "RUN_PIPELINE_SMOKE=1 against tests/e2e/test_full_pipeline_smoke.py"
    fi
    if $WITH_SUMMARY_EVAL; then
        echo ""
        echo "  --with-summary-eval: would ensure --with-llm-test is up, then run" \
            "scripts/bench/run-summary-eval.sh --inputs smoke --runs 1 --judge none (NOT a gate verdict)"
    fi
    echo ""
    echo "(--list-overlays/--dry-run: nothing started)"
    exit 0
fi

# --------------------------------------------------------------------------- preconditions
resolve_needed_overlays

if [[ "$RUN_BACKEND" == "true" || "$RUN_E2E" == "true" || "$WITH_GPU_DIARIZATION" == "true" || "$WITH_MUTATION_TESTS" == "true" || "$WITH_PIPELINE_SMOKE" == "true" || "$WITH_SUMMARY_EVAL" == "true" ]]; then
    if ! curl -sf "http://localhost:${BACKEND_PORT:?}/health" >/dev/null 2>&1; then
        echo -e "${RED}error:${NC} dev backend not reachable at :${BACKEND_PORT} — run ./opentr.sh start dev first" >&2
        exit "$EXIT_PRECONDITION"
    fi

    # Queue-liveness preflight (issue #630 / B6): the backend HTTP health check above proves the
    # web process answers — it does NOT prove the cpu queue is being consumed. A wedged prefork
    # worker leaves /health green for hours while every task dispatched to the cpu queue sits
    # forever; that produced a 51-minute run of confusing test failures with no clear cause.
    # Cheapest honest check: dispatch the existing, already-lightweight system.update_gpu_stats
    # task (backend/app/tasks/system/utility.py, routed to the "cpu" queue, already fired every 5
    # minutes by celery beat) and require it completes within a few seconds, not the 300s
    # file-processing timeout — this must fail FAST, not eventually.
    CPU_WORKER_CONTAINER="$(overlay_container_name celery-cpu-worker)"
    if [[ -z "$CPU_WORKER_CONTAINER" ]]; then
        echo -e "${RED}error:${NC} celery-cpu-worker container not found/running — run ./opentr.sh start dev first" >&2
        exit "$EXIT_PRECONDITION"
    fi
    echo -e "${YELLOW}==>${NC} checking the cpu queue is actually being consumed (not just backend HTTP up)"
    if ! docker exec "$CPU_WORKER_CONTAINER" python -c '
import sys
import time

from app.core.celery import celery_app

r = celery_app.send_task("system.update_gpu_stats", queue="cpu")
for _ in range(20):
    if r.ready():
        sys.exit(0 if r.successful() else 1)
    time.sleep(0.5)
sys.exit(2)
' >/dev/null 2>&1; then
        echo -e "${RED}error:${NC} the cpu queue did not consume a trivial task within 10s — likely a wedged worker." >&2
        echo -e "  Check: ${YELLOW}./opentr.sh logs celery-cpu-worker${NC}" >&2
        echo -e "  And:   ${YELLOW}docker exec $CPU_WORKER_CONTAINER celery -A app.core.celery inspect stats${NC}" >&2
        exit "$EXIT_PRECONDITION"
    fi

    # Started below, ONCE, together with --gpu-scale / --with-llm-test when those are asked for.
    NEED_OVERLAY_SETUP=true
fi
if [[ ("$RUN_E2E" == "true" && "$E2E_SMOKE" == "false") || "$WITH_PIPELINE_SMOKE" == "true" ]]; then
    if ! curl -sf "http://localhost:${FRONTEND_PORT:?}" >/dev/null 2>&1; then
        echo -e "${RED}error:${NC} dev frontend not reachable at :${FRONTEND_PORT} — run ./opentr.sh start dev first" >&2
        exit "$EXIT_PRECONDITION"
    fi
fi
# RUN_BACKEND/RUN_E2E precondition block above already calls setup_overlays when either phase
# runs; if only RUN_FRONTEND is set, no overlay is ever needed (OVERLAY_TIER has no frontend-only
# entries), so nothing further to do here.

# Gate on project_gpu_count's output being a COUNT before anything compares it numerically.
#
# A separate function purely so it can be driven directly by
# backend/tests/unit/tooling/test_dev_test_gpu_scale_selection.py — the call site below is inside an
# `if $WITH_GPU_SCALE` block that would otherwise need the whole stack to reach. Echoes the
# count on success, and on failure echoes what it got instead (for the caller's message) and
# returns 1. Empty, "0", "two" and " " are all failures; "1" is a legitimate answer, so the
# caller — not this function — decides what a count of 1 means.
validate_project_gpu_count() {
    local count="${1:-}"
    if [[ "$count" =~ ^[1-9][0-9]*$ ]]; then
        printf '%s\n' "$count"
        return 0
    fi
    printf 'not a positive integer: %q\n' "$count"
    return 1
}

# --with-gpu-scale (B4): explicit opt-in only, never auto-started under any other flag. Detects
# how many GPUs THIS PROJECT has configured (not the host's raw GPU count) and either exercises
# the real topology or skips cleanly with a stated reason — same command works unmodified on a
# single-project-GPU host (this one) and a future multi-GPU one.
if $WITH_GPU_SCALE; then
    # ⚠️ An unvalidated count is a hardware CLAIM this script never measured. `project_gpu_count`
    # runs python + python-dotenv against .env; in a git worktree (no .env, no backend/venv —
    # the case this script's own docs call out) it prints NOTHING, and `[[ "" -lt 2 ]]` is TRUE
    # in bash. So a failed probe printed "only 1 GPU available for this project" and silently
    # dropped the multi-GPU leg — on a host whose CLAUDE.md says that leg must run, and where
    # treating the machine as single-GPU is a documented cost, not a safe default.
    if ! PROJECT_GPU_COUNT="$(validate_project_gpu_count "$(project_gpu_count)")"; then
        echo -e "${RED}error:${NC} --with-gpu-scale: could not determine this project's GPU count" \
            "($PROJECT_GPU_COUNT)." >&2
        echo -e "  project_gpu_count needs python-dotenv in ${YELLOW}backend/venv${NC} and a" \
            "readable ${YELLOW}.env${NC} — a git worktree has neither unless they were linked in." >&2
        echo -e "  Refusing to guess: an unmeasured '1 GPU' would skip the multi-GPU leg silently." >&2
        exit "$EXIT_PRECONDITION"
    fi
    if [[ "$PROJECT_GPU_COUNT" -lt 2 ]]; then
        echo -e "${YELLOW}==>${NC} --with-gpu-scale: only 1 GPU available for this project" \
            "(one engine card in ENGINE_GPU_DEVICE_IDS, or ENGINE_GPU_DEVICE_ID == GPU_SCALE_DEVICE_ID) — not starting the --gpu-scale topology"
        # ⚠️ NO `--deselect=tests/integration/test_gpu_scale_smoke_live.py` here, deliberately.
        # A FILE-level deselect is wider than the condition it is reacting to: two of that
        # file's three tests carry `multi_gpu` (they need a running celery-worker-gpu-scaled),
        # but test_default_worker_is_registered_in_dual_gpu_mode deliberately does NOT — commit
        # 48fc6593 says so explicitly, because it asserts the DEFAULT worker is registered,
        # which is true on a single-GPU deployment too and carries its own
        # GPU_SCALE_DEFAULT_WORKER skipif. The marker-based deselection in
        # run-integration-tests.sh (MULTI_GPU_FILTER, which DETECTS the topology) already
        # removes exactly the two that need it, and only when it is absent. Deselecting the
        # file as well removed a test that had been deliberately left selectable.
    else
        echo -e "${YELLOW}==>${NC} --with-gpu-scale: $PROJECT_GPU_COUNT distinct project GPUs configured" \
            "— bringing up the --gpu-scale worker topology"
        EXTRA_START_FLAGS+=(--gpu-scale)
        echo -e "  ${YELLOW}NOTE:${NC} this run does not revert the --gpu-scale topology automatically —" \
            "run './opentr.sh start dev' (no --gpu-scale) afterward to drop back to the single default worker."
    fi
fi

# --with-pipeline-smoke / --with-summary-eval: explicit opt-in only, reserve a real GPU (LLM_TEST_GPU_DEVICE_ID,
# default 2 — an idle secondary card, never this project's own GPU 1). Same "bring it up if
# not already there" shape as --with-gpu-scale above, but unlike that one this container is
# cheap to tear back down, so it does — only if THIS run was the one that started it.
if $WITH_PIPELINE_SMOKE || $WITH_SUMMARY_EVAL; then
    LLM_TEST_PORT="${LLM_TEST_PORT:-5195}"
    LLM_TEST_CONTAINER="$(overlay_container_name llm-test-vllm)"
    if [[ -n "$LLM_TEST_CONTAINER" ]]; then
        echo -e "${YELLOW}==>${NC} --with-pipeline-smoke: llm-test-vllm already up ($LLM_TEST_CONTAINER) — leaving it"
    else
        echo -e "${YELLOW}==>${NC} --with-pipeline-smoke: bringing up --with-llm-test (real GPU-backed model," \
            "can take several minutes on a cold model download)"
        # Set BEFORE the start: a start or health wait that fails (exit 3) or is interrupted
        # still stops the GPU-holding container from the exit trap. No poll afterwards: the one
        # start below is `up --wait`, which waits for llm-test-vllm's healthcheck
        # (deploy/compose/dev/docker-compose.llm-test.yml, GET /v1/models).
        LLM_TEST_STARTED_BY_US=true
        EXTRA_START_FLAGS+=(--with-llm-test)
    fi
    # Only the pipeline smoke reads this; the summary eval talks to the vLLM endpoint directly.
    $WITH_PIPELINE_SMOKE && export RUN_PIPELINE_SMOKE=1
fi

# ONE stack start for the whole run, with the union of every flag this run needs: the phase
# overlays, --gpu-scale and --with-llm-test. Each used to be its own `opentr.sh start dev`, and
# each start recreated the app services with only its own flag, so a later start dropped an
# earlier overlay's env (dev-test-overlays.sh, setup_overlays) and the stack was recreated up to
# three times.
if $NEED_OVERLAY_SETUP || ((${#EXTRA_START_FLAGS[@]})); then
    setup_overlays ${EXTRA_START_FLAGS[@]+"${EXTRA_START_FLAGS[@]}"}
fi

# Phases are about to write to the stack: arm the end-of-run sweep (see the trap above).
if $RUN_BACKEND || $RUN_E2E || $WITH_PIPELINE_SMOKE || $WITH_MUTATION_TESTS; then
    TDS_SWEEP_ENABLED=1
    tds_own_entry_sweep_for_children
fi

declare -a PHASE_NAMES=()
declare -a PHASE_STATUS=()
declare -a PHASE_LOGS=()
declare -a PHASE_SECONDS=()

run_phase() {
    local name="$1"; shift
    local log
    log="$REPORT_DIR/$(echo "$name" | tr ' /' '__').log"
    echo -e "${YELLOW}==>${NC} $name"
    local start end elapsed
    start=$(date +%s)
    if "$@" 2>&1 | tee "$log"; then
        local rc=${PIPESTATUS[0]}
    else
        local rc=${PIPESTATUS[0]}
    fi
    end=$(date +%s)
    elapsed=$((end - start))

    PHASE_NAMES+=("$name")
    PHASE_LOGS+=("$log")
    PHASE_SECONDS+=("$elapsed")
    if [[ "$rc" -eq 0 ]]; then
        PHASE_STATUS+=("PASS")
        echo -e "${GREEN}<==${NC} $name — PASS (${elapsed}s)"
    elif [[ "$rc" -eq "$PHASE_NOT_MEASURED_EXIT" ]]; then
        # NOT MEASURED is its own verdict, distinct from both. Both wrapped test scripts exit
        # 4 when one of their phases declined to be counted — run-integration-tests.sh (mass
        # skips past a ceiling, or a check with no evidence) and, since the e2e phase grew the
        # same accounting, scripts/test/e2e/run-e2e.sh. Folding that into PASS is what let a
        # 733-second phase that had printed
        # "NOT MEASURED" for itself be reported here as a green backend phase; folding it into
        # FAIL would be a lie in the other direction and would train people to ignore it.
        # Recorded here, re-emitted as EXIT_NOT_MEASURED (5) at the bottom — see that constant.
        PHASE_STATUS+=("NOT MEASURED (phase exit $rc)")
        echo -e "${YELLOW}<==${NC} $name — NOT MEASURED, exit $rc (${elapsed}s)"
    elif [[ "$rc" -eq "$EXIT_HARNESS" ]]; then
        PHASE_STATUS+=("HARNESS FAILED (phase exit $rc)")
        echo -e "${RED}<==${NC} $name — HARNESS FAILED, exit $rc (${elapsed}s): not a verdict on the code"
    else
        PHASE_STATUS+=("FAIL (exit $rc)")
        echo -e "${RED}<==${NC} $name — FAIL exit $rc (${elapsed}s)"
    fi
}

# The run's exit code from PHASE_STATUS: a failed phase outranks a harness failure, which outranks
# NOT MEASURED, which outranks a pass.
overall_exit_code() {
    local rc=0 status
    for status in "${PHASE_STATUS[@]}"; do
        case "$status" in
            PASS) ;;
            "NOT MEASURED"*) [[ "$rc" -eq 0 ]] && rc=$EXIT_NOT_MEASURED ;;
            "HARNESS FAILED"*) [[ "$rc" -ne "$EXIT_GATE" ]] && rc=$EXIT_HARNESS ;;
            *) rc=$EXIT_GATE ;;
        esac
    done
    echo "$rc"
}

# shellcheck source=scripts/lib/dev-test-quiesce.sh
source "$REPO_ROOT/scripts/lib/dev-test-quiesce.sh"

# shellcheck source=scripts/lib/engine-smoke-phase.sh
source "$REPO_ROOT/scripts/lib/engine-smoke-phase.sh"
ENGINE_SMOKE_FAILED=false
engine_smoke_phase || ENGINE_SMOKE_FAILED=true # first; a failure keeps the two phases below from starting
if [[ "$RUN_BACKEND" == "true" ]] && ! $ENGINE_SMOKE_FAILED; then
    backend_flags=(--cleanup)
    $OVERLAY_ONLY && backend_flags=(--overlay-only "${backend_flags[@]}")
    if [[ "$E2E_SMOKE" == "true" ]]; then
        backend_flags=(--e2e-smoke "${backend_flags[@]}")
    elif [[ "$NO_COVERAGE" != "true" ]]; then
        backend_flags=(--coverage "${backend_flags[@]}")
    fi
    $SEARCH_QUALITY && backend_flags=(--search-quality "${backend_flags[@]}")
    $HOST_VENV && backend_flags=(--host-venv "${backend_flags[@]}")
    # Additive, and guarded against duplicating --fast's own --e2e-smoke.
    if $GATE_E2E_SMOKE && [[ "$E2E_SMOKE" != "true" ]]; then
        backend_flags=(--e2e-smoke "${backend_flags[@]}")
    fi
    run_phase "backend (run-integration-tests.sh ${backend_flags[*]})" \
        "$REPO_ROOT/scripts/test/run-integration-tests.sh" "${backend_flags[@]}"
fi

if [[ "$RUN_E2E" == "true" ]] && ! $ENGINE_SMOKE_FAILED; then
    # The browser suite must not start while the stack is still draining the backend phase's
    # work — see await_stack_quiesce above for the measurements.
    await_stack_quiesce

    # Per-run junit XML for the three e2e phases, beside this run's other logs. run-e2e.sh
    # OWNS the skip accounting and the per-phase ceilings (this script owns no test logic —
    # see the header), and reports a phase that skipped past its ceiling by exiting 4, which
    # run_phase above already renders as NOT MEASURED. So the e2e phase reaches the same
    # verdict the backend phase does, without a second copy of the rule living here.
    export E2E_ARTIFACT_DIR="$E2E_DEFAULT_ARTIFACT_DIR"
    # test_settings_pipeline.py opts in on this: the stack is the one st_require checked above
    # (code=bind), so it serves this checkout's admin pipeline view.
    export E2E_PIPELINE_VIEW="${E2E_PIPELINE_VIEW:-1}"
    if $OVERLAY_ONLY; then
        run_phase "e2e (run-e2e.sh -m overlay_gated)" \
            env E2E_CUSTOM_SKIP_CEILING=0 "$REPO_ROOT/scripts/test/e2e/run-e2e.sh" -m overlay_gated
    elif $E2E_RELEASE; then
        run_phase "e2e (run-e2e-release.sh, release journeys)" \
            "$REPO_ROOT/scripts/test/e2e/run-e2e-release.sh"
    else
        run_phase "e2e (run-e2e.sh, full suite)" \
            "$REPO_ROOT/scripts/test/e2e/run-e2e.sh"
    fi
fi

if [[ "$RUN_FRONTEND" == "true" ]]; then
    run_phase "frontend (frontend-check.sh --check-only)" \
        "$REPO_ROOT/scripts/dev/frontend-check.sh" --no-claude --check-only
fi

if $WITH_GPU_DIARIZATION; then
    run_phase "engine GPU diarization tests (run-diarization-gpu-tests.sh)" \
        "$REPO_ROOT/scripts/test/run-diarization-gpu-tests.sh"
fi

if $WITH_MUTATION_TESTS; then
    run_phase "mutation testing ($MUTATION_TEST_MODULE, run-mutation-tests.sh)" \
        "$REPO_ROOT/scripts/test/run-mutation-tests.sh" --module "$MUTATION_TEST_MODULE"
fi

if $WITH_SUMMARY_EVAL; then
    # No test-data sweep arming above for this phase on purpose: it writes only under
    # $SUMMARY_EVAL_WORK_DIR (outside the repo), never to the stack's database or storage.
    SUMMARY_EVAL_WORK="${SUMMARY_EVAL_WORK_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/summary-eval}"
    if [[ -f "$SUMMARY_EVAL_WORK/arms/new.json" ]]; then
        run_phase "summary eval wiring (run-summary-eval.sh --inputs smoke; no verdict)" \
            "$REPO_ROOT/scripts/bench/run-summary-eval.sh" --inputs smoke --runs 1 --judge none \
            --llm-base-url "http://localhost:${LLM_TEST_PORT:-5195}/v1" \
            --arm old=@module --arm "new=$SUMMARY_EVAL_WORK/arms/new.json"
    else
        run_phase "summary eval wiring (no new-rules arm file: NOT MEASURED)" \
            bash -c "echo 'no $SUMMARY_EVAL_WORK/arms/new.json; the lead supplies the new-rules arm' >&2; exit $PHASE_NOT_MEASURED_EXIT"
    fi
fi

if $WITH_PIPELINE_SMOKE; then
    # Its own artifact dir: this also goes through run-e2e.sh's three phases, so under
    # `--full --with-pipeline-smoke` it would otherwise overwrite the full suite's junit
    # reports with a one-file run's.
    E2E_ARTIFACT_DIR="$(artifacts_dir pipeline-smoke "$REPORT_DIR/pipeline-smoke-xml")"
    export E2E_ARTIFACT_DIR
    run_phase "pipeline smoke (upload->ASR/diarize->search->real-LLM chat)" \
        "$REPO_ROOT/scripts/test/e2e/run-e2e.sh" backend/tests/e2e/test_full_pipeline_smoke.py -v
fi

# Stopped here (before the report) rather than left to the exit trap, so the GPU is free
# as soon as the last phase that needs it is done; the trap covers every early exit.
if $LLM_TEST_STARTED_BY_US; then
    echo -e "${YELLOW}==>${NC} llm-test-vllm: stopping it (this run started it)"
    docker stop "$(overlay_container_name llm-test-vllm)" >/dev/null 2>&1 || true
    LLM_TEST_STARTED_BY_US=false
fi

echo ""
echo "=============================================================="
echo " run-dev-tests report — $REPORT_DIR"
echo "=============================================================="
for i in "${!PHASE_NAMES[@]}"; do
    printf "  %-55s %s (%ss)\n" "${PHASE_NAMES[$i]}" "${PHASE_STATUS[$i]}" "${PHASE_SECONDS[$i]}"
done
overall_rc=$(overall_exit_code)
echo "=============================================================="
# Overlay audit trail (B7): so a green run is auditable — was Keycloak actually up for real, or
# did the tests just skip clean because the DB flag was off and nobody noticed?
echo " overlays this run resolved as needed"
echo "=============================================================="
if $NO_OVERLAYS; then
    echo "  --no-overlays given — auto-detection/reconciliation skipped entirely"
elif [[ ${#OVERLAYS_NEEDED[@]} -eq 0 ]]; then
    echo "  (none needed)"
else
    for flag in "${OVERLAYS_NEEDED[@]}"; do
        state="already up"
        for f in "${OVERLAYS_STARTED_BY_US[@]}"; do [[ "$f" == "$flag" ]] && state="started by this run"; done
        printf "  %-16s %s\n" "--with-$flag" "$state"
    done
    for key in "${!AUTH_KEYS_TOUCHED[@]}"; do
        echo "  auth_config.$key forced true for this run (was ${AUTH_PRIOR_VALUE[$key]}, restored on exit)"
    done
fi
echo "=============================================================="
if [[ "$overall_rc" -eq 0 ]]; then
    echo -e "${GREEN}ALL PHASES PASSED${NC}"
elif [[ "$overall_rc" -eq "$EXIT_NOT_MEASURED" ]]; then
    echo -e "${YELLOW}NO PHASE FAILED, BUT ONE OR MORE VERIFIED NOTHING${NC} — exit $EXIT_NOT_MEASURED."
    echo -e "${YELLOW}A NOT MEASURED phase is not a green run. The phase log names what it${NC}"
    echo -e "${YELLOW}declined to count. Every phase that CAN report NOT MEASURED — the backend${NC}"
    echo -e "${YELLOW}gate's skip-watched phases and all three e2e phases — runs with -rs, so${NC}"
    echo -e "${YELLOW}grep that phase's log for SKIPPED. Both scripts also write junit XML${NC}"
    echo -e "${YELLOW}(backend: $GATE_ARTIFACT_DIR, e2e: $E2E_DEFAULT_ARTIFACT_DIR).${NC}"
elif [[ "$overall_rc" -eq "$EXIT_HARNESS" ]]; then
    echo -e "${RED}A PHASE'S HARNESS FAILED${NC} — exit $EXIT_HARNESS, not a verdict on the code; see the phase log"
else
    echo -e "${RED}ONE OR MORE PHASES FAILED${NC} — see logs above for the failing phase(s)"
fi
echo "Full logs: $REPORT_DIR"

exit "$overall_rc"
