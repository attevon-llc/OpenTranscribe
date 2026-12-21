#!/bin/bash
#
# Dispatcher for the local full-application test matrix documented in
# docs-site/docs/developer-guide/full-test-matrix.md.
#
# THIS SCRIPT OWNS NO TEST LOGIC OF ITS OWN. Every leg wraps an existing script
# (scripts/test/run-backend-tests.sh, scripts/guards/validate-deployments.sh,
# scripts/test/run-integration-tests.sh, scripts/test/run-auth-e2e.sh,
# scripts/engine/engine-smoke.sh, scripts/test/lite-smoke.sh, scripts/test/gpu-scale-smoke.sh,
# scripts/release-tests/*, scripts/release/release.sh). If a leg needs new behaviour, the
# behaviour belongs in the wrapped script, not here.
#
# ANTI-STALENESS (the reason this file exists rather than a hand-run checklist)
# -------------------------------------------------------------------------
# scripts/guards/validate-deployments.sh keeps its deployment matrix from drifting out
# of sync with opentr.sh by parsing the doc's flag list and failing when a
# documented flag has no matrix row. This script applies the same technique in
# the other direction: it parses full-test-matrix.md's leg identifiers and
# fails loudly if a documented leg has no LEGS entry here, or a LEGS entry has
# no matching leg in the doc. Never add a leg to one without the other in the
# same commit.
#
# Usage:
#   scripts/test/test-matrix.sh <1|2|3|4|all|pre-release> [--only <leg>] [--expect-head <sha>]
#                          [--reuse] [--json] [--dry-run] [--yes]
#   scripts/test/test-matrix.sh --list
#
# THE GATED ROUND (one pinned commit, one verdict file): --expect-head <sha> refuses to start
# (exit 3, before any leg) on a dirty tree or a HEAD that is not <sha>. Every run writes
# .test-matrix/<timestamp>/status.tsv beside REPORT.md: one line per leg,
# `leg<TAB>verdict<TAB>commit<TAB>seconds`, verdict one of PASS FAIL SKIP BLOCKED ABORT. A red
# leg is never retried into green: a fix round reruns only the legs the fix touched
# (`--only <leg>`), on the new pinned commit, and gets its own directory and status.tsv.
#
# --reuse: a leg listed in REUSABLE_LEGS that passed on the same content key (scripts/pipeline/cache.py:
# the tree, the command, the declared environment and the tool versions) is not run again; its row
# is `PASS` with a fifth column `reused_from=<run dir>`. A PASS (and only a PASS) of a clean tree is
# recorded for the next run.
#
# Exit codes: 0 pass · 1 gate failed · 2 misuse · 3 precondition unmet · 4 operator abort.
# Identical meaning to scripts/release/release.sh's contract.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# shellcheck source=scripts/lib/stack-target.sh
source "$SCRIPT_DIR/../lib/stack-target.sh"
cd "$REPO_ROOT" || exit 1

EXIT_GATE=1
EXIT_MISUSE=2
EXIT_PRECONDITION=3
EXIT_ABORT=4
# 5 = every leg that RAN passed, but at least one reported NOT MEASURED (exit 4 under the
# smoke contract). Distinct from 0 on purpose: the report and the summary already name the
# uncovered legs, but a caller reading only $? could not tell a fully measured green matrix
# from one whose diarization/gpu-scale/lite legs never executed. Same discipline as
# security-scan.sh's 1-vs-2 split (issue #681) — "measured, and fine" and "never measured"
# are different outcomes and must not share an exit code.
EXIT_NOT_MEASURED=5
# 70 = the wrapped runner's own harness broke (sysexits.h EX_SOFTWARE; run-backend-tests.sh,
# run-integration-tests.sh, run-dev-tests.sh and run-e2e.sh use it): no test verdict exists. A red
# leg, labelled HARNESS FAILED so it is not read as a product failure, never a pass or a SKIP.
EXIT_HARNESS=70

DOC="docs-site/docs/developer-guide/full-test-matrix.md"
# Stage 3 (prod deployment mode) has its own page, split out of $DOC.
DOC_PROD="docs-site/docs/developer-guide/test-matrix-prod.md"

# The commit-stage hooks CI skips because a push-stage hook supersedes them, read from the workflow
# so leg 1.1 cannot drift from it (see the 1.1 entry in LEGS).
OT_SUPERSEDED_COMMIT_HOOKS="$(sed -n 's/^  SUPERSEDED_COMMIT_HOOKS: //p' .github/workflows/pre-commit.yml)"
[[ -n "$OT_SUPERSEDED_COMMIT_HOOKS" ]] || {
    echo "test-matrix: SUPERSEDED_COMMIT_HOOKS not found in .github/workflows/pre-commit.yml" >&2; exit 1
}
export OT_SUPERSEDED_COMMIT_HOOKS
# The engine Rust gate hooks, which CI SKIPs in both pre-commit legs because engine.yml runs them:
# leg 1.1b skips them the same way and legs 1.1e-lint, 1.1e-test and 1.1e-doc run their push-stage arms (H-3).
OT_ENGINE_GATE_HOOKS="$(sed -n 's/^  ENGINE_GATE_HOOKS: //p' .github/workflows/pre-commit.yml)"
[[ -n "$OT_ENGINE_GATE_HOOKS" ]] || {
    echo "test-matrix: ENGINE_GATE_HOOKS not found in .github/workflows/pre-commit.yml" >&2; exit 1
}
export OT_ENGINE_GATE_HOOKS
# The chart gate hook (helm-static runs deploy/helm/tests/static.sh), which CI SKIPs because
# helm.yml runs it: leg 1.1b skips it too, because leg 1.11 runs the same script.
OT_CHART_GATE_HOOKS="$(sed -n 's/^  CHART_GATE_HOOKS: //p' .github/workflows/pre-commit.yml)"
[[ -n "$OT_CHART_GATE_HOOKS" ]] || {
    echo "test-matrix: CHART_GATE_HOOKS not found in .github/workflows/pre-commit.yml" >&2; exit 1
}
export OT_CHART_GATE_HOOKS

# shellcheck source=scripts/lib/log.sh
source "$SCRIPT_DIR/../lib/log.sh"

MODE_LIST=false
MODE_DRY_RUN=false
JSON_OUT=false
ASSUME_YES=false
# ⚠️ DEFAULT OFF, AND DELIBERATELY NOT IMPLIED BY --yes. See check_stage3_precondition.
AUTO_STOP_STACK=false
STACK_WAS_STOPPED_BY_US=false
ONLY=""
STAGE_ARG=""
EXPECT_HEAD=""
REUSE=false

# ------------------------------------------------------------- the leg table
#
# id|stage|description|command|exit-contract
#
# EVERY leg's "command" is a REAL, runnable command line, and run_leg() executes
# it for every stage. Stages 2/3/4 used to be precondition-checked only: they
# verified the stack was up/down and then wrote `NOT-MEASURED ... execution is a
# separate, future effort` to the report and returned 0. So `test-matrix.sh all`
# exited 0 having proven the eight fast static checks and the leg table's own
# doc-sync — and nothing about GPU scaling, diarization, lite mode, auth, PKI,
# fresh install or upgrade, despite listing all of them. A placeholder that
# reads like coverage is worse than no leg at all.
#
# THIS FILE STILL OWNS NO TEST LOGIC. Every command below is an existing script
# invoked with the flags full-test-matrix.md already documents for that leg.
# Where a leg needs a sequence, it calls the script that already owns that
# sequence (stage 3 -> scripts/release/65-rehearse.sh, which is the same thing
# `scripts/release/release.sh rehearse` runs; stage 4 -> scripts/release/50-scan.sh).
# Those stage scripts are pure: only release.sh writes the .release/<v>/ ledger,
# so running them from here cannot corrupt a real release's recorded state. Leg 2a is the one
# exception, on purpose: it runs `release.sh test`, so its ledger entry is the round's single
# gate run on the built legs and `tag` accepts it instead of running the gate a second time.
#
# exit-contract selects how the leg's exit code is READ, because this repo has
# two conventions and conflating them would misreport results:
#   standard  0 pass · non-zero fail · 3 blocked · 4 operator abort · 5 NOT MEASURED
#                                                 (release.sh / this script's own)
#   smoke     0 pass · 1 fail · 4 NOT MEASURED  (gpu-scale/engine/lite-smoke)
#
# ⚠️ NOT MEASURED is **5** under `standard` and **4** under `smoke`, deliberately. 4 is
# already "operator abort" in the standard contract, so a standard leg that verified nothing
# needed a code of its own rather than a reinterpretation of one in use — otherwise
# run-dev-tests.sh's honest "a phase declined to be counted" would print as
# `ABORT — the leg reported an operator abort`, which is the exact class of false verdict
# this contract exists to prevent.
#
# Note 4 means "operator abort" in the standard contract and "not measured" in
# the smoke one. That divergence is real and pre-existing; declaring it per leg
# is how this script reads each verdict correctly instead of calling a smoke
# script's honest "I could not measure this" an operator abort.
#
# A smoke leg's "not measured" is recorded as SKIP (never PASS) and, since it
# would otherwise vanish into a 0, propagates to THIS script's own exit code as
# EXIT_NOT_MEASURED (5). See the note beside that constant.
LEGS=(
    # The commit-stage hooks CI skips because a push-stage hook supersedes them (frontend-check,
    # bandit, ...) are skipped here too, read from the workflow so the list cannot drift: leg 1.1b
    # runs their supersets, and running both made one stage-1 run build the frontend checks twice.
    "1.1|1|safe-precommit full run|SKIP=\$OT_SUPERSEDED_COMMIT_HOOKS scripts/dev/safe-precommit.sh run --all-files|standard"
    # The push-stage tier (frontend production build, whole-tree bandit): `--all-files` alone runs
    # default-stage hooks only, so leg 1.1 does not prove what CI's second pre-commit step proves.
    # The engine gate hooks are skipped, as CI's push leg skips them: legs 1.1e-* run them. So is the
    # chart gate hook: leg 1.11 runs the same deploy/helm/tests/static.sh.
    "1.1b|1|safe-precommit push-stage run|SKIP=\$OT_ENGINE_GATE_HOOKS,\$OT_CHART_GATE_HOOKS scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push|standard"
    # The push-stage engine arms, through the entry engine.yml and the hooks call, in three legs
    # that overlap. Started first and in the background (BACKGROUND_LEGS): the engine compile is the
    # longest part of stage 1. Each leg builds in a cargo target dir of its own (engine-cargo-hook.sh,
    # "Target dirs"), so none waits on another's cargo lock; the doc arm also keeps a dir per feature
    # leg so a warm run re-documents only what changed. Every arm of a leg runs, and any failure
    # fails the leg. The commit-stage arms (fmt, shear, kernels) stay in leg 1.1.
    # test_test_matrix_engine_leg.py proves 1.1b + the three 1.1e-* legs = the push stage.
    "1.1e-lint|1|engine Rust gates, lint arms (background)|rc=0; for arm in clippy check patched deny; do scripts/engine/engine-cargo-hook.sh \"\$arm\" && continue; rc=1; echo \"engine arm \$arm failed\" >&2; done; exit \$rc|standard"
    "1.1e-test|1|engine Rust gates, test arm (background)|scripts/engine/engine-cargo-hook.sh test|standard"
    "1.1e-doc|1|engine Rust gates, doc arm (background)|scripts/engine/engine-cargo-hook.sh doc|standard"
    # Legs 1.3, 1.4, 1.5 and 1.7 are not here: each ran a check one of the two hook legs above
    # already runs, so a stage-1 run executed it twice or three times (REMOVED_LEGS names the
    # covering hook). A check lives in exactly one leg of a stage-1 run.
    # Legs 1.2 and 1.10 each publish last.* of one checkout, so each gets its own OT_TEST_OUT_DIR.
    # The backend unit/API suite, run here, not re-reported: a stage-1 run has no stack, so it
    # migrates a throwaway Postgres with this tree's alembic, as leg 1.10 does. (It used to be
    # `--require-fresh --summary`, which needed a run nobody had made and ran no test itself.)
    "1.2|1|backend unit/API suite (throwaway DB)|OT_TEST_OUT_DIR=\"\${OT_TEST_OUT_DIR:-\$PWD/.test-matrix/out}/1.2\" scripts/test/run-backend-tests.sh --throwaway-db|standard"
    # No --json: the flag changes only the output, and without it the command is the one `verify` runs.
    "1.6|1|deployment matrix validation|scripts/guards/validate-deployments.sh|standard"
    "1.8|1|route coverage|backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json|standard"
    "1.9|1|dependency advisory audit|python3 scripts/security/dependency-audit.py|standard"
    # Needs no stack: --throwaway-db migrates a disposable Postgres with this tree's own alembic.
    "1.10|1|migration gate (throwaway DB)|OT_TEST_OUT_DIR=\"\${OT_TEST_OUT_DIR:-\$PWD/.test-matrix/out}/1.10\" scripts/test/run-backend-tests.sh --throwaway-db tests/integration/test_migrations.py -m integration|standard"
    # Step 1 of the chart test leg, from pinned images; no cluster. The two installs are Scenario H of leg 3.
    "1.11|1|helm chart static checks|deploy/helm/tests/static.sh|standard"
    "2b|2|Cycle 2B — GPU scaling|scripts/test/gpu-scale-smoke.sh|smoke"
    "2c|2|Cycle 2C — engine readiness|scripts/engine/engine-smoke.sh|smoke"
    "2d|2|Cycle 2D — lite/cpu-only topology|scripts/test/lite-smoke.sh|smoke"
    # Leg 2a IS the release `test` stage (R-4): on the legs `build` made, its own fresh stack runs
    # run-dev-tests.sh --full --all-overlays --search-quality, then run-auth-e2e.sh --cleanup
    # --skip-pki and the first-run wizard (60-test.sh). One gate run per round: the
    # `test` entry it records in .release/<v>/ is the one `tag` reads, so `release.sh run` does
    # not run the gate again. Last in stage 2 because it needs the dev stack STOPPED (its fresh
    # stack takes the same GPU), while 2b-2d need it up; see check_release_test_precondition.
    "2a|2|Cycle 2A — release.sh test on the built legs: integration gate + full e2e + frontend + auth e2e + first-run (real vLLM leg excluded, see doc)|scripts/release/release.sh test \"\$(tr -d '[:space:]' < VERSION)\"|standard"
    # Leg 3 runs Scenario A (fresh install), B (upgrade) AND C (lite) — 65-rehearse.sh:141-163.
    # There used to be a separate "3-lite" leg invoking test-lite-mode.sh --yes as well, so
    # `test-matrix.sh 3` ran the ~30-45 minute lite rehearsal TWICE. It was not always
    # redundant: 65-rehearse.sh gained Scenario C after the leg was written, and the doc still
    # described the stage script as "A then B". Removed rather than skipped inside
    # 65-rehearse.sh, because this file's contract is that leg 3 IS what
    # `scripts/release/release.sh rehearse` runs — one engine, two callers. To run lite alone:
    #   ./scripts/release-tests/test-lite-mode.sh --yes
    "3|3|deployment mode rehearsal (fresh-install + upgrade + lite)|scripts/release/65-rehearse.sh \"\$(tr -d '[:space:]' < VERSION)\"|standard"
    "3-pki|3|PKI/mTLS (prod+nginx only)|scripts/ops/pki/run-pki-e2e-leg.sh --yes|standard"
    "4|4|image/release gates confirmation|scripts/release/50-scan.sh \"\$(tr -d '[:space:]' < VERSION)\"|standard"
)

# --reuse: the legs whose verdict follows from the tree, the declared environment and the tools of
# the named fingerprint classes (scripts/pipeline/cache.py). Never here: 1.9 asks advisory
# databases that change daily, 1.6 validates the untracked .env, and stages 2-4 read a running
# stack, registries and images.
# id|fingerprint classes
REUSABLE_LEGS=(
    "1.1|hooks python node rust"
    "1.1b|hooks python node"
    "1.1e-lint|hooks rust"
    "1.1e-test|hooks rust"
    "1.1e-doc|hooks rust"
    "1.2|python stack"
    "1.8|python"
    "1.10|python stack"
    "1.11|python stack"
)

# Leg ids that used to exist: `--only <id>` says where the check runs now instead of "unknown leg".
# id|covering leg and hook
REMOVED_LEGS=(
    "1.3|leg 1.1 (hooks audit-tests and audit-tests-selftest, the backend audit and its self-test) and leg 1.1b (hook frontend-build runs the frontend test auditor and its self-test)"
    "1.4|leg 1.1b (hook frontend-build: i18n, svelte-check, vitest with floors, the frontend audits and the vite build; hook guard-eslint-ratchet: eslint). Leg 1.1 skips the commit-stage frontend-check that 1.1b supersedes"
    "1.5|leg 1.1b (hook docs-build)"
    "1.7|leg 1.1 (hook version-consistency, the same --mode ci)"
    "1.1e|legs 1.1e-lint, 1.1e-test and 1.1e-doc (the same arms of engine-cargo-hook.sh, split so they overlap)"
    "2a-overlays|leg 2a (release.sh test runs run-dev-tests.sh --full --all-overlays --search-quality, so every overlay-dependent test runs with its overlay up)"
    "2a-auth|leg 2a (release.sh test runs run-auth-e2e.sh --cleanup --skip-pki on its fresh stack)"
)

usage() {
    cat <<'EOF'
Usage: scripts/test/test-matrix.sh <1|2|3|4|all|pre-release> [options]
       scripts/test/test-matrix.sh --list

  1|2|3|4|all   Run the named stage (or all four, in order) from full-test-matrix.md. A gated
                round whose G0 already ran stage 1 runs `2` then `3`, never `all`, which
                starts at stage 1 again (release-run-details.md, "Before you start")
  pre-release   Beside `release.sh run` only: the legs no release stage runs (1.1, 1.1b, 1.1e-*,
                1.2, 1.8, 1.10, 1.11, 2b, 2c, 2d, 3-pki)
  --only <leg>  Run a single leg id (e.g. 1.2, 2b, 3-pki)
  --expect-head <sha>
                Refuse (exit 3, no leg runs) unless the tree is clean and HEAD is <sha>
                (a full or abbreviated commit id). Every run also writes status.tsv
                (leg, verdict, commit, seconds) beside REPORT.md.
  --reuse       Report a leg in REUSABLE_LEGS that passed on the same content key as REUSED
                (status.tsv: PASS plus `reused_from=<run dir>`) instead of running it, and
                record each new PASS of a clean tree (scripts/pipeline/cache.py)
  --list        Print every leg parsed from the doc, run nothing
  --json        Machine-readable {stage, leg, status, criteria[], next[]} lines
  --dry-run     Print every command that would run, execute nothing
  --yes         Bypass confirmation prompts (required for stage 3)
  --auto-stop-stack
                Let leg 2a and stage 3 run `./opentr.sh stop` when the dev stack is up.
                DEFAULT OFF, and NOT implied by --yes. Stage 2 requires the dev
                stack UP and stage 3 requires it STOPPED, so without this flag
                `test-matrix.sh all` reports every stage-3 leg BLOCKED — by
                design, because stopping an operator's running deployment is not
                a decision this script gets to make silently. The restart command
                is printed when it stops the stack and again in the summary.

Environment: OT_LOCAL_IMAGES_TAG=vX.Y.Z runs 3-pki on the legs `release.sh build vX.Y.Z`
made (start prod --local-images) instead of building prod images again.

Exit codes: 0 pass, 1 gate failed, 2 misuse, 3 precondition unmet, 4 operator abort.
EOF
}

# ------------------------------------------------------------ arg parsing
POSITIONAL=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --list)
            MODE_LIST=true; shift
            ;;
        --dry-run)
            MODE_DRY_RUN=true; shift
            ;;
        --json)
            JSON_OUT=true; shift
            ;;
        --yes)
            ASSUME_YES=true; shift
            ;;
        --auto-stop-stack)
            AUTO_STOP_STACK=true; shift
            ;;
        --reuse)
            REUSE=true; shift
            ;;
        --only)
            ONLY="$2"; shift 2
            ;;
        --expect-head)
            [[ $# -ge 2 ]] || {
                log_error "--expect-head needs a commit id"; exit $EXIT_MISUSE
            }
            EXPECT_HEAD="$2"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        -*)
            log_error "unknown option: $1"
            usage; exit $EXIT_MISUSE
            ;;
        *)
            POSITIONAL+=("$1"); shift
            ;;
    esac
done
[[ ${#POSITIONAL[@]} -ge 1 ]] && STAGE_ARG="${POSITIONAL[0]}"

# --------------------------------------------------------- anti-staleness
#
# Every LEGS id must appear in the doc, and every doc-declared leg must appear
# in LEGS. Stage 1 legs are matched against the doc's 8-row table by row
# number; stage 2/3/4 legs are matched against their header anchors.
check_doc_sync() {
    local page
    for page in "$DOC" "$DOC_PROD"; do
        [[ -f "$page" ]] || {
            log_error "doc missing at $page — anti-staleness check cannot run"
            return $EXIT_GATE
        }
    done

    local missing_in_doc=() missing_in_script=()

    # Stage 1: doc has a "| N | \`cmd\`" row for each numbered leg (1b is leg 1.1b).
    local stage1_rows
    stage1_rows="$(grep -cE '^\| [0-9]+[be]? \| ' "$DOC" || true)"
    for n in 1 1b 1e 2 6 8 9 10 11; do
        grep -qE "^\| $n \| " "$DOC" || missing_in_doc+=("1.$n")
    done
    [[ "$stage1_rows" -ge 9 ]] || missing_in_doc+=("stage1-table-incomplete(${stage1_rows}/9)")

    # Stage 2/3/4: doc has the matching header/anchor text.
    grep -q "Cycle 2A" "$DOC" || missing_in_doc+=("2a")
    grep -q "Cycle 2B" "$DOC" || missing_in_doc+=("2b")
    grep -q "Cycle 2C" "$DOC" || missing_in_doc+=("2c")
    grep -q "Cycle 2D" "$DOC" || missing_in_doc+=("2d")
    grep -q "## Stage 3" "$DOC_PROD" || missing_in_doc+=("3")
    grep -qi "PKI/mTLS is prod" "$DOC_PROD" || missing_in_doc+=("3-pki")
    grep -q "## Stage 4" "$DOC" || missing_in_doc+=("4")
    grep -q "test-matrix.sh pre-release" "$DOC" || missing_in_doc+=("pre-release")

    # Reverse direction: every doc leg id has a LEGS entry.
    local doc_leg_ids=(1.1 1.1b 1.1e-lint 1.1e-test 1.1e-doc 1.2 1.6 1.8 1.9 1.10 1.11 2a 2b 2c 2d 3 3-pki 4)
    for id in "${doc_leg_ids[@]}"; do
        local found=false
        for entry in "${LEGS[@]}"; do
            [[ "${entry%%|*}" == "$id" ]] && found=true && break
        done
        [[ "$found" == "true" ]] || missing_in_script+=("$id")
    done

    if [[ ${#missing_in_doc[@]} -gt 0 || ${#missing_in_script[@]} -gt 0 ]]; then
        log_error "doc/script leg mismatch — anti-staleness check failed"
        [[ ${#missing_in_doc[@]} -gt 0 ]] && log_error "  legs in script, not documented (or doc anchor renamed): ${missing_in_doc[*]}"
        [[ ${#missing_in_script[@]} -gt 0 ]] && log_error "  legs in doc, not implemented in LEGS: ${missing_in_script[*]}"
        return $EXIT_GATE
    fi
    return 0
}

# -------------------------------------------------------------------- list
list_legs() {
    for entry in "${LEGS[@]}"; do
        IFS='|' read -r id stage desc cmd contract <<<"$entry"
        contract="${contract:-standard}"
        if [[ "$JSON_OUT" == "true" ]]; then
            printf '{"leg":"%s","stage":%s,"description":"%s","command":"%s","exit_contract":"%s"}\n' \
                "$id" "$stage" "$desc" "$cmd" "$contract"
        else
            printf "  %-6s stage %s  [%-8s] %-60s %s\n" "$id" "$stage" "$contract" "$desc" "$cmd"
        fi
    done
}

# --------------------------------------------------------- stage 2/3/4 preconditions
service_reachable() {
    local host="$1" port="$2"
    (exec 3<>"/dev/tcp/${host}/${port}") >/dev/null 2>&1 && {
        exec 3>&- 3<&-; return 0
    }
    return 1
}

check_stage2_precondition() {
    # The one live dev stack, resolved by compose labels (never a stock-port probe, which a
    # different stack can answer), and asserted healthy with the schema at this checkout's head.
    st_target --stock || {
        log_error "Stage 2 needs the dev stack reachable — start it: ./opentr.sh start dev [overlays for the cycle]"
        return $EXIT_PRECONDITION
    }
    st_require healthy schema-head || {
        log_error "Stage 2 needs the dev stack healthy and at this checkout's schema head (see the stack-target line above)"
        return $EXIT_PRECONDITION
    }
    return 0
}

# Leg 2a is `release.sh test`: it builds nothing and brings up its own fresh stack on the built
# legs, whose preflight refuses another OpenTranscribe stack holding its GPU
# (fresh_stack_check_gpu_capacity). Asked here, before the fresh stack spends minutes starting,
# with the same explicit --auto-stop-stack consent as stage 3. A missing legs.tsv is the stage's
# own exit 3 ("run release.sh build first"), read as BLOCKED like any other.
check_release_test_precondition() {
    if [[ "$AUTO_STOP_STACK" == "true" ]] && service_reachable localhost 5174; then
        log_note "${YELLOW}--auto-stop-stack: stopping the dev stack so leg 2a's fresh stack can take its GPU${NC}"
        log_note "${YELLOW}  restart it afterwards with: ./opentr.sh start dev${NC}"
        ./opentr.sh stop >/dev/null 2>&1 || log_note "  ${YELLOW}warn${NC}: ./opentr.sh stop reported a problem; continuing to the port check"
        STACK_WAS_STOPPED_BY_US=true
    fi
    if service_reachable localhost 5174; then
        log_error "Leg 2a (release.sh test) needs the dev stack STOPPED: its fresh stack takes the same GPU. Run: ./opentr.sh stop"
        log_error "  (or pass --auto-stop-stack to let this script do it; it is deliberately not implied by --yes)"
        return $EXIT_PRECONDITION
    fi
    return 0
}

check_stage3_precondition() {
    local id="${1:-}"

    # ── The UP/STOPPED deadlock, and why the escape hatch is EXPLICIT ────────────────────
    #
    # Stage 2 requires the dev stack reachable on 5174 (check_stage2_precondition) and leaves
    # it running — `run-dev-tests.sh` does not stop what it did not start. Stage 3 requires it
    # STOPPED, because the release-test scenarios bind the stock 5173-5180 ports under the
    # stock `opentranscribe-*` names, deliberately, so the run exercises what a real user's
    # install produces.
    #
    # So `test-matrix.sh all` could never finish: leg `3` hit the refusal below and legs
    # `3-lite`/`3-pki` then found 5174 still reachable (the release-test cleanup they run
    # first correctly refuses to touch a LIVE stack) and reported BLOCKED too. Three legs,
    # every run, structurally.
    #
    # ⚠️ It is `--auto-stop-stack`, default OFF, and NOT implied by `--yes`. `--yes` says "I
    # accept the hours and the image rebuilds"; it does not say "you may stop the deployment
    # I am using". Those are different consents and one must not be spent on the other. The
    # restart command is printed at the moment of stopping, not only at the end, because the
    # thing that follows takes hours.
    if [[ "$AUTO_STOP_STACK" == "true" ]] && service_reachable localhost 5174; then
        log_note ""
        log_note "${YELLOW}--auto-stop-stack: stopping the dev stack so stage 3 can bind the stock ports${NC}"
        log_note "${YELLOW}  restart it afterwards with: ./opentr.sh start dev${NC}"
        # `opentr.sh stop` returns once compose has stopped the containers, which releases their
        # published ports; the port check below judges the result, with no poll in between.
        ./opentr.sh stop >/dev/null 2>&1 || log_note "  ${YELLOW}warn${NC}: ./opentr.sh stop reported a problem; continuing to the port check"
        STACK_WAS_STOPPED_BY_US=true
    fi

    if service_reachable localhost 5174; then
        # Leg "3" (scripts/release/65-rehearse.sh, Scenario B = test-upgrade.sh) deliberately
        # leaves its stack running afterward "for inspection" — the right default when a human
        # runs `release.sh rehearse` standalone and wants to poke at what just upgraded.
        #
        # But inside `test-matrix.sh all`/`3`, that same leftover release-test stack (never a
        # live operator deployment — this check already refused to let leg "3" itself start
        # unless the field was clear) then permanently blocks every subsequent stage-3 leg from
        # binding the same stock 5173-5180 ports: leg "3-lite"/"3-pki" would see 5174 reachable
        # forever and report BLOCKED without ever reaching their own preflight. That is the exact
        # collision scripts/ops/pki/run-pki-e2e-leg.sh's own teardown preamble already exists to
        # handle for itself — generalized here so "3-lite" (which has no such preamble of its
        # own) gets the same chance, and so the precondition check clears the field BEFORE either
        # sibling leg starts rather than leaving it to a leg that might not have the guard.
        #
        # Leg "3" itself gets none of this: if 5174 is reachable when "3" is what is being
        # checked, that is a real precondition violation (the live/dev stack was never stopped),
        # not a release-test remnant this stage created — clearing it here would be tearing down
        # something that might not be this stage's to touch.
        if [[ "$id" != "3" ]]; then
            log_note "  clearing a leftover release-test stack from an earlier stage-3 leg..."
            # OT_RELEASE_TEST_RESET_VOLUMES=1 makes --cleanup also remove stale
            # opentranscribe_* stock volumes (lib/guardrails.sh's gr_cleanup, opt-in
            # step 3c) — not just containers. Without it, leg "3"'s named volumes
            # (owned by leg "3"'s own run, not this cleanup pass) survive every
            # --cleanup call here, and the next fresh-install leg ("3-lite"/"3-pki")
            # inherits leg "3"'s database credentials and fails its own preflight
            # ("A fresh-install test against these is NOT a fresh install"). This is
            # the same live-marker-verified removal gr_preflight already runs on a
            # standalone invocation, never a raw `docker volume rm`.
            # ⚠️ `|| true` is deliberate — one scenario having nothing to clean must not
            # abort the pass — but the OUTPUT must not go with it (issue #900). gr_cleanup
            # now fails when it finishes with stock-named containers still standing, and
            # that message names both the leftovers and the command that clears them. Sent
            # to /dev/null, the only symptom left is the port check below, whose remedy
            # ("./opentr.sh stop") is the wrong advice for this cause and sends the operator
            # looking at the dev stack instead of at the previous leg's residue.
            local _clean_log _scenario
            # In the ledger dir, not a bare mktemp: kept with the run's other evidence, and
            # never orphaned in /tmp by an interrupted matrix (issue #1195).
            mkdir -p "$LEDGER_DIR"
            _clean_log="$LEDGER_DIR/release-test-cleanup.log"
            for _scenario in test-fresh-install test-upgrade test-lite-mode; do
                if ! OT_RELEASE_TEST_RESET_VOLUMES=1 \
                    "./scripts/release-tests/${_scenario}.sh" --cleanup --yes \
                    >"$_clean_log" 2>&1; then
                    log_note "  ${YELLOW}warn${NC}: ${_scenario} --cleanup did not complete:"
                    sed 's/^/    /' "$_clean_log" >&2
                fi
            done
            # Each --cleanup returns after `compose down`, so the ports are free or the check
            # below says they are not; no poll.
        fi
        if service_reachable localhost 5174; then
            log_error "Stage 3 requires the dev stack STOPPED (it rebuilds and rehearses against prod images). Run: ./opentr.sh stop"
            log_error "  (or pass --auto-stop-stack to let this script do it; it is deliberately not implied by --yes)"
            return $EXIT_PRECONDITION
        fi
    fi
    return 0
}

check_stage4_tooling() {
    # Warnings, not a precondition: 50-scan.sh degrades per missing scanner and reports what it
    # actually ran. Saying so up front keeps a thin scan from reading as a thorough one.
    local missing=()
    command -v trivy >/dev/null 2>&1 || missing+=(trivy)
    command -v grype >/dev/null 2>&1 || missing+=(grype)
    command -v syft >/dev/null 2>&1 || missing+=(syft)
    if ((${#missing[@]} > 0)); then
        log_note "  ${YELLOW}warn${NC}: not on PATH — scan coverage reduced: ${missing[*]}"
    fi
    return 0
}

# ------------------------------------------------------------ leg outcomes
#
# Outcomes, and none of them is a generic placeholder:
#   PASS     the leg ran and its own criteria held
#   FAIL     the leg ran and did not pass (log path recorded); the run exits 1
#   SKIP     the leg ran and reported, in its own words, that it COULD NOT MEASURE this here
#            (smoke-contract exit 4) — always accompanied by that script's stated reason
#   ABORT    the leg reported a standard-contract operator abort (4); the run exits 4
#   BLOCKED  the leg reported a standard-contract unmet precondition (3); the run exits 3
#
# ABORT and BLOCKED exist so a declined `I UNDERSTAND` prompt, or a precondition the leg
# discovered internally, cannot be recorded as a failed test. Before this, every non-zero was
# a FAIL, so "the operator said no" and "the rehearsal found a regression" looked identical.
#
# A SKIP does not fail the run, but it is counted and printed loudly at the end, the same
# discipline scripts/guards/audit-tests.py uses for its DEFERRED count: a green matrix must never be
# mistaken for a fully measured one.
SKIP_COUNT=0
declare -a SKIPPED_LEGS=()

# not_measured_reason LOG_FILE
#   Pull the wrapped script's own "NOT MEASURED" explanation out of its log, so the report says
#   WHY rather than repeating a generic sentence. Falls back to the last non-empty line.
not_measured_reason() {
    local log_file="$1" line
    line="$(grep -m1 -iE 'not measured' "$log_file" 2>/dev/null | sed 's/^[[:space:]]*//')"
    [[ -n "$line" ]] || line="$(grep -v '^[[:space:]]*$' "$log_file" 2>/dev/null | tail -1)"
    [[ -n "$line" ]] || line="no reason reported by the leg"
    echo "$line"
}

# -------------------------------------------------------------- execution
#
# ONE execution path for every stage. Stage-specific work happens BEFORE it (which precondition,
# whether --yes is required); the run itself, the exit-code reading and the report line are
# identical everywhere. Stages 2/3/4 used to stop after the precondition and write a
# NOT-MEASURED placeholder — see the LEGS header for why that had to go.
run_leg_inner() {
    local id="$1"
    local entry desc cmd stage contract
    for entry in "${LEGS[@]}"; do
        [[ "${entry%%|*}" == "$id" ]] && {
            IFS='|' read -r _ stage desc cmd contract <<<"$entry"; break
        }
    done
    if [[ -z "${cmd:-}" ]]; then
        local removed
        for removed in "${REMOVED_LEGS[@]}"; do
            [[ "${removed%%|*}" == "$id" ]] && {
                log_error "leg $id was removed: its check runs in ${removed#*|}"; return $EXIT_MISUSE
            }
        done
        log_error "unknown leg: $id"; return $EXIT_MISUSE
    fi
    contract="${contract:-standard}"

    # T-13: leg 2a's frontend phase is the check leg 1.1b's frontend-build hook runs. When this
    # round already has 1.1b PASS on this clean commit, 60-test.sh is told where (it re-checks the
    # row) and runs the gate without it; otherwise the full gate runs.
    local leg_env=()
    if [[ "$id" == "2a" ]]; then
        local proof
        proof="$(frontend_proof_file)"
        if [[ -n "$proof" ]]; then
            leg_env=("OT_FRONTEND_PROVEN_BY=$proof")
            log_note "  2a: leg 1.1b PASS on $PINNED_COMMIT ($proof): the frontend phase is not repeated"
        else
            log_note "  2a: no leg 1.1b PASS on $PINNED_COMMIT under .test-matrix/ (a dirty tree never matches): the frontend phase runs"
        fi
    fi

    if [[ "$MODE_DRY_RUN" == "true" ]]; then
        log_note "[dry-run] $id ($desc) [$contract]: ${leg_env[*]:+${leg_env[*]} }$cmd"
        return 0
    fi

    local reuse_key="" reuse_tree="" reused_from
    if [[ "${REUSE:-false}" == "true" ]] && reuse_key_for "$id" "$cmd"; then
        if reused_from="$(result_cache lookup "$reuse_key" --field run_dir)"; then
            LEG_VERDICT=PASS
            LEG_REUSED_FROM="${reused_from:-unknown}"
            echo "PASS  $id  $desc  (REUSED from $LEG_REUSED_FROM: same content key, not run again)" >>"$REPORT_FILE"
            log_note "  ${GREEN}REUSED${NC}: PASS on the same content key in $LEG_REUSED_FROM"
            return 0
        fi
    fi

    case "$stage" in
        1) ;;
        2)
            if [[ "$id" == "2a" ]]; then
                check_release_test_precondition || return $?
            else
                check_stage2_precondition || return $?
            fi
            ;;
        3)
            [[ "$ASSUME_YES" == "true" ]] || {
                log_error "Stage 3 leg $id needs --yes (it rebuilds images and rehearses real deployments for hours)"; return $EXIT_ABORT
            }
            check_stage3_precondition "$id" || return $?
            ;;
        4) check_stage4_tooling ;;
        *)
            log_error "leg $id has an unknown stage: $stage"; return $EXIT_MISUSE
            ;;
    esac

    mkdir -p "$LEDGER_DIR"
    local log_file="$LEDGER_DIR/${id}.log"
    local started elapsed leg_rc=0

    log_note "→ $id: $desc"
    started=$(date +%s)
    env ${leg_env[@]+"${leg_env[@]}"} bash -c "$cmd" >"$log_file" 2>&1 || leg_rc=$?
    elapsed=$(($(date +%s) - started))
    LEG_SECONDS=$elapsed

    if [[ $leg_rc -eq 0 ]]; then
        LEG_VERDICT=PASS
        echo "PASS  $id  $desc  (${elapsed}s)" >>"$REPORT_FILE"
        log_note "  ${GREEN}PASS${NC} (${elapsed}s)"
        # Only here: no other verdict is ever recorded. cache.py refuses if the tree moved.
        if [[ -n "$reuse_key" ]] && ! result_cache record --key "$reuse_key" --tree "$reuse_tree" \
            --leg "$id" --verdict PASS --run-dir "$LEDGER_DIR" --log "$log_file" --wall "$elapsed" >/dev/null; then
            log_note "  ${YELLOW}warn${NC}: the PASS was not recorded for reuse (see above); the verdict stands"
        fi
        return 0
    fi

    # Exit 4 means two different things in this repo (see the LEGS header): "operator abort"
    # under the standard contract, "NOT MEASURED" under the smoke one. Read it per the leg's
    # declared contract rather than guessing.
    if [[ "$contract" == "standard" && $leg_rc -eq 4 ]]; then
        LEG_VERDICT=ABORT
        echo "ABORT  $id  $desc  (operator abort, ${elapsed}s — see $log_file)" >>"$REPORT_FILE"
        log_note "  ${YELLOW}ABORT${NC} — the leg reported an operator abort, not a failure"
        return $EXIT_ABORT
    fi
    if [[ "$contract" == "standard" && $leg_rc -eq 3 ]]; then
        LEG_VERDICT=BLOCKED
        echo "BLOCKED  $id  $desc  (precondition unmet, ${elapsed}s — see $log_file)" >>"$REPORT_FILE"
        log_note "  ${YELLOW}BLOCKED${NC} — precondition unmet inside the leg; see $log_file"
        return $EXIT_PRECONDITION
    fi
    # Standard contract, exit 5 = NOT MEASURED. Distinct from the smoke contract's 4 for the
    # reason the LEGS header gives: under `standard`, 4 is already "operator abort", so a leg
    # that verified nothing needed a code of its own rather than a reinterpretation of one that
    # is in use. run-dev-tests.sh (leg 2a) returns it when a phase declined to be counted.
    if [[ "$contract" == "standard" && $leg_rc -eq $EXIT_NOT_MEASURED ]]; then
        local std_reason
        std_reason="$(not_measured_reason "$log_file")"
        LEG_VERDICT=SKIP
        echo "SKIP  $id  $desc  — NOT MEASURED: $std_reason  (see $log_file)" >>"$REPORT_FILE"
        log_note "  ${YELLOW}SKIP${NC} — NOT MEASURED: $std_reason"
        SKIP_COUNT=$((SKIP_COUNT + 1))
        SKIPPED_LEGS+=("$id: $std_reason")
        return 0
    fi
    if [[ "$contract" == "smoke" && $leg_rc -eq 4 ]]; then
        local reason
        reason="$(not_measured_reason "$log_file")"
        LEG_VERDICT=SKIP
        echo "SKIP  $id  $desc  — NOT MEASURED: $reason  (see $log_file)" >>"$REPORT_FILE"
        log_note "  ${YELLOW}SKIP${NC} — NOT MEASURED: $reason"
        SKIP_COUNT=$((SKIP_COUNT + 1))
        SKIPPED_LEGS+=("$id: $reason")
        return 0
    fi

    LEG_VERDICT=FAIL
    local harness=""
    [[ $leg_rc -eq $EXIT_HARNESS ]] && harness=" HARNESS FAILED: the runner broke, so no test verdict exists;"
    echo "FAIL  $id  $desc ${harness} (exit $leg_rc, ${elapsed}s — see $log_file)" >>"$REPORT_FILE"
    log_note "  ${RED}FAIL${NC}${harness} exit $leg_rc (${elapsed}s) — see $log_file"
    return $EXIT_GATE
}

# result_cache ARGS...: scripts/pipeline/cache.py on this checkout, isolated from the caller's Python.
result_cache() {
    "${OT_PIPELINE_PYTHON:-python3}" -I "$REPO_ROOT/scripts/pipeline/cache.py" --repo "$REPO_ROOT" "$@"
}

# reuse_key_for ID CMD: set reuse_key and reuse_tree (the caller's locals) for a REUSABLE_LEGS leg.
# Returns 1, with a note, when the leg is not reusable or the tree is dirty (no key, no record).
reuse_key_for() {
    local entry classes=() class args=() line
    for entry in "${REUSABLE_LEGS[@]}"; do
        [[ "${entry%%|*}" == "$1" ]] && read -r -a classes <<<"${entry#*|}"
    done
    if [[ ${#classes[@]} -eq 0 ]]; then
        log_note "  --reuse: leg $1 reads state outside the tree; it always runs"
        return 1
    fi
    for class in "${classes[@]}"; do args+=(--env-class "$class"); done
    if ! line="$(result_cache key --leg "$1" --command "$2" --entry scripts/test/test-matrix.sh "${args[@]}")"; then
        log_note "  --reuse: no content key for leg $1 (a dirty tree is never keyed); it runs and is not recorded"
        return 1
    fi
    read -r reuse_key reuse_tree <<<"$line"
}

# frontend_proof_file: the newest status.tsv of this checkout's runs with leg 1.1b PASS on the pinned
# commit, or nothing. A run on a dirty tree records "<sha>-dirty", so it never matches; neither does
# this run when its own tree is dirty.
frontend_proof_file() {
    [[ "$PINNED_COMMIT" != *-dirty && "$PINNED_COMMIT" != unknown ]] || return 0
    local f
    while IFS= read -r f; do
        if awk -F'\t' -v c="$PINNED_COMMIT" '$1 == "1.1b" && $2 == "PASS" && $3 == c { found = 1 } END { exit !found }' "$f" 2>/dev/null; then
            echo "$f"
            return 0
        fi
    done < <(printf '%s\n' "$REPO_ROOT"/.test-matrix/*/status.tsv | sort -r)
}

# Writes the machine-readable verdict line for a leg, whatever way run_leg_inner ended: a
# precondition that refused the leg before it ran leaves LEG_VERDICT empty and is read from the
# exit code it returned. A leg is run once; nothing here, or anywhere in this script, retries it.
run_leg() {
    LEG_VERDICT=""
    LEG_SECONDS=0
    LEG_REUSED_FROM=""
    local rc=0
    run_leg_inner "$1" || rc=$?
    if [[ "$MODE_DRY_RUN" == "true" || $rc -eq $EXIT_MISUSE ]]; then
        return $rc
    fi
    if [[ -z "$LEG_VERDICT" ]]; then
        case $rc in
            "$EXIT_PRECONDITION") LEG_VERDICT=BLOCKED ;;
            "$EXIT_ABORT") LEG_VERDICT=ABORT ;;
            *) LEG_VERDICT=FAIL ;;
        esac
    fi
    # A reused leg is a PASS row with a fifth column; readers of the first three columns
    # (frontend_proof_file, 60-test.sh frontend_proven_by) treat it as the PASS it is.
    printf '%s\t%s\t%s\t%s%s\n' "$1" "$LEG_VERDICT" "$PINNED_COMMIT" "$LEG_SECONDS" \
        "${LEG_REUSED_FROM:+$'\t'reused_from=$LEG_REUSED_FROM}" >>"$STATUS_FILE"
    return $rc
}

# Legs that start before the rest of their stage and are collected at its end (H-3).
BACKGROUND_LEGS=(1.1e-lint 1.1e-test 1.1e-doc)

# The background legs still running, by pid; each is also its process group (see below).
BG_RUNNING=()

# start_background_leg ID: run the leg in a subshell, its notes kept aside to replay in order.
# Sets BG_PID. The subshell appends its own REPORT.md and status.tsv lines. Job control is on for
# the launch only, so the subshell leads its own process group: an interrupt can then stop the
# whole leg (bash -c, the hook script, cargo) with one signal, and the terminal's SIGINT does not
# reach it unasked.
start_background_leg() {
    mkdir -p "$LEDGER_DIR"
    set -m
    (run_leg "$1") 2>"$LEDGER_DIR/$1.notes" &
    BG_PID=$!
    set +m
    BG_RUNNING+=("$BG_PID")
    log_note "→ $1 started in the background (pid $BG_PID); its notes follow when it ends"
}

# term_background_legs: SIGTERM to every running background leg's process group (the jobs this
# script started, nothing else), then wait for each to end. Never SIGKILL: a leg that needs time
# to stop gets it. On INT or TERM the trap below calls it and exits as an operator abort; a
# foreground leg has already received the terminal's SIGINT itself, and bash runs the trap once
# that leg has returned. The end of the script calls it too, so no leg outlives a normal exit.
term_background_legs() {
    local pid
    for pid in "${BG_RUNNING[@]}"; do
        log_note "${YELLOW}stopping background leg process group $pid with SIGTERM and waiting for it${NC}"
        kill -TERM -- "-$pid" 2>/dev/null || true
    done
    for pid in "${BG_RUNNING[@]}"; do
        wait "$pid" 2>/dev/null || true
        # `wait` reaps only the group leader, which dies on the signal at once; the leg's own
        # processes (bash -c, the hook script, cargo) got the same SIGTERM and may still be in their
        # handlers. The leg has ended when its process group is empty: kill -0 on a group fails
        # with ESRCH then (POSIX kill(2)). Without this the dispatcher exited before a busy host
        # had run the leg's TERM handler (D-067).
        while kill -0 -- "-$pid" 2>/dev/null; do sleep 0.1; done
    done
    BG_RUNNING=()
}
trap 'term_background_legs; exit "$EXIT_ABORT"' INT TERM

# finish_background_leg ID PID: wait for it (GNU Bash `wait <pid>` returns that child's status),
# replay its notes, and count a SKIP the subshell could not count for this shell.
finish_background_leg() {
    local rc=0 verdict pid still=()
    wait "$2" || rc=$?
    for pid in "${BG_RUNNING[@]}"; do [[ "$pid" == "$2" ]] || still+=("$pid"); done
    BG_RUNNING=(${still[@]+"${still[@]}"})
    cat "$LEDGER_DIR/$1.notes" >&2
    verdict="$(awk -F'\t' -v id="$1" '$1 == id { v = $2 } END { print v }' "$STATUS_FILE")"
    if [[ "$verdict" == SKIP ]]; then
        SKIP_COUNT=$((SKIP_COUNT + 1))
        SKIPPED_LEGS+=("$1: $(not_measured_reason "$LEDGER_DIR/$1.log")")
    fi
    return $rc
}

# run_stage STAGE [ID...]: the stage's legs in LEGS order, or only the listed ones. Background legs
# start first and are waited for before the stage returns, so they never overlap the next stage.
run_stage() {
    local stage="$1" rc=0 id s i
    shift
    local only=" $* " bg_ids=() bg_pids=()
    for entry in "${LEGS[@]}"; do
        IFS='|' read -r id s _ _ <<<"$entry"
        [[ "$s" == "$stage" && ("$only" == "  " || "$only" == *" $id "*) ]] || continue
        case " ${BACKGROUND_LEGS[*]:-} " in *" $id "*) ;; *) continue ;; esac
        if [[ "$MODE_DRY_RUN" == "true" ]]; then
            run_leg "$id" || rc=$?
            continue
        fi
        start_background_leg "$id"
        bg_ids+=("$id")
        bg_pids+=("$BG_PID")
    done
    for entry in "${LEGS[@]}"; do
        IFS='|' read -r id s _ _ <<<"$entry"
        [[ "$s" == "$stage" && ("$only" == "  " || "$only" == *" $id "*) ]] || continue
        case " ${BACKGROUND_LEGS[*]:-} " in *" $id "*) continue ;; esac
        run_leg "$id" || rc=$?
    done
    for i in "${!bg_ids[@]}"; do
        finish_background_leg "${bg_ids[$i]}" "${bg_pids[$i]}" || rc=$?
    done
    return $rc
}

# R8: what to run BESIDE `release.sh run`, never beside `test-matrix.sh all`. A leg is left out only
# when a release stage runs its exact command: `verify` runs 1.6 and 1.9, `test` IS leg 2a,
# `rehearse` IS leg 3 and `scan` IS leg 4. 1.1, 1.2 and 1.8 are here because no release stage runs
# them: 30-verify.sh runs neither hook tier, no backend summary and no route-coverage audit.
# Union check: tests/unit/tooling/test_test_matrix_pre_release.py proves PRE_RELEASE_LEGS plus the
# release stages cover every LEGS id, and that each covered leg's command text is in its stage.
PRE_RELEASE_LEGS=(1.1 1.1b 1.1e-lint 1.1e-test 1.1e-doc 1.2 1.8 1.10 1.11 2b 2c 2d 3-pki)
run_pre_release() {
    local s rc=0
    for s in 1 2 3 4; do run_stage "$s" "${PRE_RELEASE_LEGS[@]}" || rc=$?; done
    return $rc
}

# ------------------------------------------------------------------ main
if [[ "$MODE_LIST" == "true" ]]; then
    check_doc_sync || exit $?
    list_legs
    exit 0
fi

check_doc_sync || exit $?

if [[ "$MODE_DRY_RUN" == "true" && -z "$STAGE_ARG" && -z "$ONLY" ]]; then
    STAGE_ARG="all"
fi

[[ -n "$STAGE_ARG" || -n "$ONLY" ]] || {
    usage; exit $EXIT_MISUSE
}

# One pinned commit: with --expect-head, nothing runs unless the tree is clean and HEAD is the
# commit the round was planned against. Resolved through git so an abbreviated id works; a name
# that is not a commit refuses too.
HEAD_COMMIT="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
PINNED_COMMIT="$HEAD_COMMIT"
if [[ -n "$EXPECT_HEAD" ]]; then
    expected_full="$(git rev-parse --verify --quiet "${EXPECT_HEAD}^{commit}" 2>/dev/null || true)"
    if [[ -z "$expected_full" || "$expected_full" != "$HEAD_COMMIT" ]]; then
        log_error "--expect-head $EXPECT_HEAD does not match HEAD ($HEAD_COMMIT); no leg was run"
        exit $EXIT_PRECONDITION
    fi
    if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
        log_error "--expect-head: the working tree is dirty, so the legs would not test commit $PINNED_COMMIT; no leg was run"
        exit $EXIT_PRECONDITION
    fi
fi

# A dirty tree's legs do not test the commit, and status.tsv must not say they did (T-13 trusts a
# 1.1b PASS row only for its exact, clean commit).
[[ -z "$(git status --porcelain 2>/dev/null)" ]] || PINNED_COMMIT="${HEAD_COMMIT}-dirty"

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LEDGER_DIR="$REPO_ROOT/.test-matrix/$TIMESTAMP"
REPORT_FILE="$LEDGER_DIR/REPORT.md"
STATUS_FILE="$LEDGER_DIR/status.tsv"
if [[ "$MODE_DRY_RUN" != "true" ]]; then
    mkdir -p "$LEDGER_DIR"
    : >"$STATUS_FILE"
    {
        echo "# Test matrix run — $TIMESTAMP"
        echo
        echo "Commit: $PINNED_COMMIT"
        echo
        echo "| Status | Leg | Description |"
        echo "|---|---|---|"
    } >"$REPORT_FILE"
fi

RC=0
if [[ -n "$ONLY" ]]; then
    run_leg "$ONLY" || RC=$?
else
    case "$STAGE_ARG" in
        1 | 2 | 3 | 4) run_stage "$STAGE_ARG" || RC=$? ;;
        all) for s in 1 2 3 4; do run_stage "$s" || RC=$?; done ;;
        pre-release) run_pre_release || RC=$? ;;
        *)
            log_error "unknown stage: $STAGE_ARG (expected 1, 2, 3, 4, all, or pre-release)"; exit $EXIT_MISUSE
            ;;
    esac
fi

if [[ "$MODE_DRY_RUN" != "true" ]]; then
    # A run with skipped legs is NOT a fully measured matrix, and must not read like one.
    # Same discipline as scripts/guards/audit-tests.py's DEFERRED count.
    if ((SKIP_COUNT > 0)); then
        log_note ""
        log_note "${YELLOW}${SKIP_COUNT} leg(s) reported NOT MEASURED — this run did not cover them:${NC}"
        for s in "${SKIPPED_LEGS[@]}"; do log_note "  ⊘ $s"; done
        log_note "${YELLOW}A green matrix with skips is not a fully measured one.${NC}"
        # ...and neither is a green EXIT CODE. Only upgrade a pass: a real failure
        # (gate/precondition/abort) is the more important verdict and keeps its code.
        if ((RC == 0)); then
            log_note "${YELLOW}Exiting ${EXIT_NOT_MEASURED} (NOT MEASURED), not 0.${NC}"
            RC=$EXIT_NOT_MEASURED
        fi
    fi
    # Say it again at the end: --auto-stop-stack's banner scrolled past hours ago, and a
    # stopped dev stack is the kind of side effect that gets discovered by something else
    # failing rather than by being remembered.
    if [[ "$STACK_WAS_STOPPED_BY_US" == "true" ]]; then
        log_note ""
        log_note "${YELLOW}--auto-stop-stack stopped your dev stack. Restart it with:${NC}"
        log_note "${YELLOW}  ./opentr.sh start dev${NC}"
    fi
    log_note "Report: $REPORT_FILE"
fi

term_background_legs
exit "$RC"
