#!/bin/bash
# OpenTranscribe release orchestrator.
#
# Replaces a 168-line markdown checklist that no machine could execute and that
# had already drifted from the two other checklists describing the same process.
# Everything mechanical lives in scripts/release/NN-<stage>.sh; this file owns
# argument parsing, the ledger, and dispatch — nothing else.
#
# DESIGN RULES
#
#   * Every stage is independently runnable, skippable, and resumable. A release
#     that dies at hour three must not restart from zero.
#   * Nothing reaches the outside world implicitly. tag / publish / promote /
#     finish are the only stages that do, they are listed in .claude/settings.json
#     under `ask`, and each announces itself first.
#   * Gates are overridable, never silently. --force-<stage> proceeds but records
#     the operator and a required reason in the ledger.
#   * Every stage emits --json with a stable shape so an agent can drive this
#     without parsing prose. Logs go to stderr, JSON to stdout, never interleaved.
#
# EXIT CODES (stable — agents branch on these)
#   0  stage passed
#   1  a gate failed (fix and re-run)
#   2  misuse: bad arguments
#   3  precondition unmet (live stack up, builder unreachable, dirty worktree)
#   4  aborted by the operator
#
# Usage:
#   ./scripts/release/release.sh status
#   ./scripts/release/release.sh reset 0.5.0            # clear the ledger, keep artifacts
#   ./scripts/release/release.sh reset 0.5.0 --only rehearse   # clear only these stages' rows
#   ./scripts/release/release.sh explain publish
#   ./scripts/release/release.sh preflight 0.5.0
#   ./scripts/release/release.sh run 0.5.0 --skip scan,rehearse
#   ./scripts/release/release.sh scan 0.5.0 --force-scan "reason recorded in the ledger"
#   ./scripts/release/release.sh run 0.5.0 --from build --dry-run
#   ./scripts/release/release.sh test 0.5.0 --no-reuse  # run even if it passed on this content
#   ./scripts/release/release.sh rehearse 0.5.0 --verdict-only   # record the criteria from the
#                                                # scenario runs ot-pipeline round made (never reused)
#   ./scripts/release/release.sh run 0.5.1 --patch      # from release/0.5 — see releasing.md's
#                                                # "Cutting a patch release"

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"
# A release checks every file: no commit guard reuses a cached result (scripts/guards/_verdict_cache.py).
export OT_GUARD_CACHE=0

# shellcheck source=scripts/release-tests/lib/versions.sh
source "$SCRIPT_DIR/../release-tests/lib/versions.sh"
# shellcheck source=scripts/release/patch-lib.sh
source "$SCRIPT_DIR/patch-lib.sh"
# shellcheck source=scripts/release/live-stack-lib.sh
source "$SCRIPT_DIR/live-stack-lib.sh"

# tag_* log to stderr so --json output on stdout stays machine-parseable.
# shellcheck source=scripts/lib/log.sh
source "$SCRIPT_DIR/../lib/log.sh"
OT_LOG_TAG=release

EXIT_GATE=1
EXIT_MISUSE=2
EXIT_PRECONDITION=3
EXIT_ABORT=4

# Stage order. Mirrors `order:` in release-criteria.yaml; the YAML is the
# documentation, this array is what runs.
STAGES=(preflight bump verify build test scan rehearse tag publish smoke promote finish)

# Stages that touch the outside world. Each requires explicit intent even with
# --yes, and each has an `ask` rule in .claude/settings.json.
EXTERNAL_STAGES="tag publish promote finish"

usage() { sed -n '2,/^set -euo/{/^set -euo/d;p}' "$0" | sed 's/^# \?//'; }

# ───────────────────────────────────────────────────────────── ledger

ledger_dir() { echo "$REPO_ROOT/.release/${1:?version}"; }

ledger_record() {
    local version="$1" stage="$2" status="$3" detail="${4:-}"
    local dir
    dir="$(ledger_dir "$version")/steps"
    mkdir -p "$dir"
    {
        echo "status=$status"
        echo "when=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        echo "operator=${USER:-unknown}"
        echo "sha=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
        # R9: run_stage sets these (dynamic scope) so every number in the speed plan is
        # measurable next time. Readers use `grep -m1 '^status='`, so extra lines are safe.
        if [[ -n "${LEDGER_STARTED:-}" ]]; then echo "started=$LEDGER_STARTED"; fi
        if [[ -n "${LEDGER_DURATION_S:-}" ]]; then echo "duration_s=$LEDGER_DURATION_S"; fi
        # The content key a passing test/scan/rehearse ran on, and for a reused entry the run
        # that proved it (stage_reuse_key below).
        if [[ -n "${LEDGER_KEY:-}" ]]; then echo "key=$LEDGER_KEY"; fi
        if [[ -n "${LEDGER_REUSED_FROM:-}" ]]; then echo "reused_from=$LEDGER_REUSED_FROM"; fi
        # `[[ -n "$detail" ]] && echo ...` would make this group return 1 when
        # detail is empty (the common case), and under `set -e` that aborted the
        # whole run immediately after a SUCCESSFUL stage — the success line never
        # printed and release.sh exited 1 on a fully passing preflight.
        if [[ -n "$detail" ]]; then echo "detail=$detail"; fi
    } >"$dir/$stage"
    return 0
}

ledger_status() {
    local version="$1" stage="$2"
    local f
    f="$(ledger_dir "$version")/steps/$stage"
    [[ -f "$f" ]] && grep -m1 '^status=' "$f" | cut -d= -f2 || echo "pending"
}

# ───────────────────────────────────────────────────────────── commands

# Clear a version's ledger so the next run starts from a known state.
#
# Needed because a ledger accumulates rehearsal history: stages that failed for
# reasons since fixed, stages recorded "skipped — not implemented" before they
# existed, and stages still "pending" whose work was done by hand. A status
# table that reports any of those as current is worse than no table, and this
# repository has spent enough effort on records that quietly went stale.
#
# Only ever touches .release/<version>/ — never an artifact, image, or tag.
cmd_reset() {
    local version="${1:-}"
    [[ -n "$version" ]] || version="$(ver_to_version)"
    version="$(ver_normalize "$version")"
    local dir
    dir="$(ledger_dir "$version")"

    # --only <stage,...>: clear just those rows. `ot-pipeline round` clears `rehearse` at its start,
    # so a row from an earlier run can never stand in for the verdict this round records; rows a
    # round reuses instead of re-running (test, scan) stay, because they are the evidence tag reads.
    local -a selected=("${STAGES[@]}")
    if [[ -n "$ONLY_STAGES" ]]; then
        local want
        selected=()
        for want in ${ONLY_STAGES//,/ }; do
            if [[ " ${STAGES[*]} " != *" $want "* ]]; then
                tag_err "reset --only: '$want' is not a stage"
                return $EXIT_MISUSE
            fi
            selected+=("$want")
        done
    fi

    if [[ ! -d "$dir" ]]; then
        tag_ok "no ledger for $version — nothing to reset"
        return 0
    fi

    tag_log "this clears the release ledger for $version:"
    local s
    for s in "${selected[@]}"; do
        printf '    %-10s %s\n' "$s" "$(ledger_status "$version" "$s")" >&2
    done
    tag_warn "artifacts, images and tags are NOT touched — only the record"

    if [[ "${ASSUME_YES:-false}" != "true" ]]; then
        read -r -p "Clear the ledger for $version? [y/N] " reply
        [[ "$reply" == "y" || "$reply" == "Y" ]] || {
            tag_err "aborted"; return $EXIT_ABORT
        }
    fi

    if [[ -n "$ONLY_STAGES" ]]; then
        for s in "${selected[@]}"; do
            rm -f "${dir:?}/steps/$s" "${dir:?}/steps/$s.reuse"
        done
        tag_ok "ledger rows cleared for $version: ${selected[*]}"
        return 0
    fi
    rm -rf "${dir:?}/steps"
    tag_ok "ledger cleared for $version"
}

cmd_status() {
    local version="${1:-}"
    [[ -n "$version" ]] || version="$(ver_to_version)"
    version="$(ver_normalize "$version")"

    if [[ "${JSON_OUT:-false}" == "true" ]]; then
        local first=true
        printf '{"stage":"status","version":"%s","steps":{' "$version"
        for stage in "${STAGES[@]}"; do
            $first || printf ','
            first=false
            printf '"%s":"%s"' "$stage" "$(ledger_status "$version" "$stage")"
        done
        printf '}}\n'
        return 0
    fi

    echo -e "${BOLD}Release $version${NC}"
    echo
    ver_summary
    echo
    printf '  %-12s %s\n' "STAGE" "STATUS"
    for stage in "${STAGES[@]}"; do
        local st
        st="$(ledger_status "$version" "$stage")"
        local mark="  "
        case "$st" in
            done) mark="✓ " ;;
            failed) mark="✗ " ;;
            aborted) mark="⊘ " ;;
            overridden) mark="! " ;;
            skipped) mark="- " ;;
        esac
        printf '  %s%-12s %s\n' "$mark" "$stage" "$st"
    done
}

cmd_explain() {
    local stage="${1:-}"
    [[ -n "$stage" ]] || {
        tag_err "explain needs a stage name"; return $EXIT_MISUSE
    }
    local script
    script="$SCRIPT_DIR/$(stage_script "$stage")"
    if [[ ! -f "$script" ]]; then
        tag_err "no script for stage '$stage'"
        return $EXIT_MISUSE
    fi
    echo -e "${BOLD}Stage: $stage${NC}"
    # The stage script's own header comment IS the explanation — one source.
    sed -n '2,/^$/p' "$script" | sed 's/^# \?//'
    if [[ " $EXTERNAL_STAGES " == *" $stage "* ]]; then
        echo
        echo -e "${YELLOW}This stage changes state OUTSIDE this repository.${NC}"
    fi
}

stage_script() {
    case "$1" in
        preflight) echo "10-preflight.sh" ;;
        bump) echo "20-bump.sh" ;;
        verify) echo "30-verify.sh" ;;
        build) echo "40-build.sh" ;;
        scan) echo "50-scan.sh" ;;
        test) echo "60-test.sh" ;;
        rehearse) echo "65-rehearse.sh" ;;
        tag) echo "70-tag.sh" ;;
        publish) echo "80-publish.sh" ;;
        smoke) echo "85-smoke.sh" ;;
        promote) echo "90-promote.sh" ;;
        finish) echo "95-finish.sh" ;;
        *) echo "" ;;
    esac
}

# ─── content-keyed reuse of test, scan and rehearse (fast-pipeline plan section 4.2) ───
#
# A stage whose ledger entry is `status=done` with the SAME content key is not run again: it is
# recorded `status=done reused_from=<when it ran>` and skipped. The key (scripts/pipeline/cache.py)
# is the stage's S inputs: the tree (`HEAD^{tree}`), every leg image ID in legs.tsv (so a reused
# `test` still describes the images `tag` compares), the stage command and scripts, the declared
# environment and the tool versions of the stage's classes. `scan` adds the scanner versions and
# the UTC day: advisories change daily. A dirty tree, a missing legs.tsv, a patch-waived rehearsal
# (no key recorded) or RELEASE_NO_REUSE=1 (--no-reuse) runs the stage.
REUSABLE_STAGES="test scan rehearse"
stage_env_classes() {
    case "$1" in
        test) echo "stack python node" ;;
        scan) echo "scan stack" ;;
        rehearse) echo "stack python" ;;
    esac
}

# stage_reuse_key VERSION STAGE: print the stage's content key, or return 1 when it has none.
stage_reuse_key() {
    local version="$1" stage="$2" legs class line
    local -a args=()
    [[ " $REUSABLE_STAGES " == *" $stage "* && "${RELEASE_NO_REUSE:-0}" != "1" ]] || return 1
    legs="$(ledger_dir "$version")/legs.tsv"
    [[ -s "$legs" ]] || return 1
    for class in $(stage_env_classes "$stage"); do args+=(--env-class "$class"); done
    line="$("${OT_PIPELINE_PYTHON:-python3}" -I "$REPO_ROOT/scripts/pipeline/cache.py" --repo "$REPO_ROOT" \
        key --leg "release:$stage" --command "scripts/release/$(stage_script "$stage") $version" \
        --entry scripts/release/release.sh --images-from "$legs" "${args[@]}")" || return 1
    echo "${line%%$'\t'*}"
}

# stage_reused_from VERSION STAGE KEY: print the run a `status=done key=KEY` entry stands for.
stage_reused_from() {
    local f
    f="$(ledger_dir "$1")/steps/$2"
    [[ -n "$3" && -f "$f" ]] || return 1
    [[ "$(grep -m1 '^status=' "$f")" == "status=done" ]] || return 1
    [[ "$(grep -m1 '^key=' "$f" || true)" == "key=$3" ]] || return 1
    if grep -q '^reused_from=' "$f"; then
        sed -n 's/^reused_from=//p' "$f" | head -n 1
    else
        sed -n 's/^when=//p' "$f" | head -n 1
    fi
}

run_stage() {
    local version="$1" stage="$2"
    local script_name
    script_name="$(stage_script "$stage")"

    if [[ -z "$script_name" ]]; then
        tag_warn "stage '$stage' is not implemented yet — skipping"
        ledger_record "$version" "$stage" "skipped" "not implemented"
        return 0
    fi

    local script="$SCRIPT_DIR/$script_name"
    [[ -x "$script" ]] || {
        tag_err "missing or non-executable: $script"; return $EXIT_MISUSE
    }

    if [[ " $EXTERNAL_STAGES " == *" $stage "* ]]; then
        tag_warn "stage '$stage' publishes outside this repository"
        if [[ "${ASSUME_YES:-false}" != "true" ]]; then
            tag_err "refusing without --yes (and its .claude/settings.json ask rule)"
            return $EXIT_ABORT
        fi
    fi

    if [[ "${DRY_RUN:-false}" == "true" ]]; then
        tag_log "DRY RUN would execute: $script $version"
        return 0
    fi

    tag_log "── $stage ──"
    local rc=0
    # Read by ledger_record below (dynamic scope); local so parallel stages never share them.
    local LEDGER_STARTED LEDGER_DURATION_S LEDGER_KEY="" LEDGER_REUSED_FROM=""
    local stage_key="" reused_from=""
    # --verdict-only reads the scenario records of THIS pipeline run, so an earlier pass on the
    # same content key is no answer to it: never reused (its own pass is still keyed below).
    local -a stage_args=()
    if [[ "$stage" == "rehearse" && "${VERDICT_ONLY:-false}" == "true" ]]; then stage_args=(--verdict-only); fi
    if stage_key="$(stage_reuse_key "$version" "$stage")" && ((${#stage_args[@]} == 0)) &&
        reused_from="$(stage_reused_from "$version" "$stage" "$stage_key")"; then
        LEDGER_KEY="$stage_key"
        LEDGER_REUSED_FROM="$reused_from"
        ledger_record "$version" "$stage" "done"
        tag_ok "$stage: REUSED (passed on the same content key at $reused_from; --no-reuse runs it)"
        if [[ "${JSON_OUT:-false}" == "true" ]]; then
            printf '{"stage":"%s","version":"%s","status":"pass","reused_from":"%s","next":[]}\n' \
                "$stage" "$version" "$reused_from"
        fi
        return 0
    fi
    LEDGER_STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    local started_epoch
    started_epoch="$(date +%s)"
    RELEASE_VERSION="$version" JSON_OUT="${JSON_OUT:-false}" "$script" "${stage_args[@]}" "$version" || rc=$?
    LEDGER_DURATION_S=$(($(date +%s) - started_epoch))

    case $rc in
        0)
            # A patch's --patch waived the rehearsal scenarios rather than
            # actually running them — record why, distinct from `--skip`
            # (detail=--skip) and `--force-rehearse` (status=overridden). Only
            # `rehearse` can carry this: OT_PATCH_SKIP_REASON is set by
            # patch_prepare() specifically to control 65-rehearse.sh's own
            # scenario guard, and is empty for every other stage.
            local done_detail=""
            if [[ "$stage" == "rehearse" && -n "${OT_PATCH_SKIP_REASON:-}" ]]; then
                done_detail="patch-rehearsal-waived: ${OT_PATCH_SKIP_REASON}"
            fi
            # Only a full pass is keyed: a waived rehearsal is never reused as a run one. The key
            # was taken before the stage ran; a tree that moved since makes it unusable.
            if [[ -z "$done_detail" && -n "$stage_key" && "$(stage_reuse_key "$version" "$stage" || true)" == "$stage_key" ]]; then
                LEDGER_KEY="$stage_key"
            fi
            ledger_record "$version" "$stage" "done" "$done_detail"
            tag_ok "$stage"
            ;;
        "$EXIT_MISUSE")
            ledger_record "$version" "$stage" "failed" "misuse"
            tag_err "$stage: bad invocation"
            ;;
        "$EXIT_PRECONDITION")
            ledger_record "$version" "$stage" "failed" "precondition"
            tag_err "$stage: a precondition is unmet (see above) — this is not a gate failure"
            ;;
        "$EXIT_ABORT")
            # An abort means the operator declined the stage's own confirmation
            # prompt (e.g. rehearse's `I UNDERSTAND` gate) — nothing ran, so there
            # is nothing to accept or override. That is a different fact from a
            # gate that ran and found a real regression (the `*` branch below),
            # and the ledger must say so: `status=aborted`, never `status=failed`,
            # or a declined prompt reads identically to a broken release.
            #
            # Deliberately, `--force-<stage>` does NOT apply here. Forcing past a
            # FAILURE means "a human reviewed the regression and accepts the
            # risk" — that is a real decision to record. Forcing past an ABORT
            # would only mean "pretend the operator answered a prompt they in
            # fact declined", which is not a decision, it's a fiction. The
            # correct recovery for an abort is simply to run the stage again and
            # answer the prompt (or pass --yes upstream) — never to force it.
            if [[ -n "${FORCE_REASON[$stage]:-}" ]]; then
                tag_warn "$stage was ABORTED (operator declined a confirmation prompt), not failed"
                tag_warn "  --force-$stage does not apply to an abort — only to a real failure"
                tag_warn "  re-run '$stage' and answer the prompt (or pass --yes) instead of forcing"
            fi
            ledger_record "$version" "$stage" "aborted" "exit=$rc; operator=${USER:-unknown}"
            tag_err "$stage aborted by operator (exit $rc) — nothing ran"
            ;;
        *)
            # An overridden gate still FAILED. The distinction the ledger records
            # is that a named operator accepted the failure and said why -- the
            # Fortune-100 posture is not "no exceptions", it is "no UNDOCUMENTED
            # exceptions". A reason is mandatory, so an override cannot be a
            # reflex; there is no bare --force.
            if [[ -n "${FORCE_REASON[$stage]:-}" ]]; then
                ledger_record "$version" "$stage" "overridden" \
                    "exit=$rc; operator=${USER:-unknown}; reason=${FORCE_REASON[$stage]}"
                tag_warn "$stage FAILED (exit $rc) and was overridden by ${USER:-unknown}"
                tag_warn "  reason: ${FORCE_REASON[$stage]}"
                tag_warn "  this is recorded in the ledger and the release readiness report"
                rc=0
            else
                ledger_record "$version" "$stage" "failed" "exit=$rc"
                tag_err "$stage failed (exit $rc)"
                rc=$EXIT_GATE
            fi
            ;;
    esac
    return $rc
}

# Resolves --patch exactly once, for whichever arm invoked it (`run`, which
# loops every stage itself, or a single-stage command that calls run_stage
# directly) — see scripts/release/patch-lib.sh for why "is this a patch" has
# to be one answer rather than three.
#
# Exit MISUSE (2) when the delta is not a patch at all: nothing about the
# release was evaluated yet, so `--patch` on e.g. a minor bump is a wrong
# invocation, not a gate that ran and failed.
#
# A patch delta whose diff does NOT satisfy the (widened) waiver trigger set is
# NOT a misuse — OT_PATCH_SKIP_REASON simply stays unset and `rehearse` runs in
# full, identical to not passing --patch at all.
patch_prepare() {
    local version="$1"
    [[ "$PATCH_MODE" == "true" ]] || return 0

    local base kind
    base="$(patch_base_tag "$version")" || base=""
    kind="$(patch_release_kind "$version" "$base")"
    if [[ "$kind" != "patch" ]]; then
        tag_err "--patch: $version is a '$kind' release relative to ${base:-<no base tag found>} — not a patch"
        exit $EXIT_MISUSE
    fi

    local reason
    if reason="$(patch_rehearsal_waivable "$version")"; then
        tag_log "--patch: rehearsal waivable — $reason"
        export OT_PATCH_SKIP_REASON="$reason"
    else
        tag_warn "--patch: rehearsal NOT waivable for $version vs $base — it will run in full"
    fi
}

to_run=()
cmd_run() {
    local version="$1"; shift
    patch_prepare "$version"
    to_run=()
    local started=false

    for stage in "${STAGES[@]}"; do
        [[ -n "$FROM_STAGE" && "$started" == false && "$stage" != "$FROM_STAGE" ]] && continue
        started=true
        [[ ",$SKIP_STAGES," == *",$stage,"* ]] && {
            tag_log "skipping $stage (--skip)"
            ledger_record "$version" "$stage" "skipped" "--skip"
            continue
        }
        [[ -n "$ONLY_STAGES" && ",$ONLY_STAGES," != *",$stage,"* ]] && continue
        to_run+=("$stage")
    done

    [[ ${#to_run[@]} -gt 0 ]] || {
        tag_err "no stages selected"; return $EXIT_MISUSE
    }

    tag_log "stages: ${to_run[*]}"

    # R6: when `rehearse` and `smoke` both run, the dev stack is stopped once for rehearse and
    # restarted once after smoke, not bounced in between. Opt out: RELEASE_DEFER_STACK_RESTORE=0.
    # If the run ends early, the EXIT trap restores a stack the release stopped (marker file),
    # never one the operator stopped by hand.
    if [[ " ${to_run[*]} " == *" rehearse "* && " ${to_run[*]} " == *" smoke "* ]]; then
        export RELEASE_DEFER_STACK_RESTORE="${RELEASE_DEFER_STACK_RESTORE:-1}"
    fi
    RUN_VERSION_FOR_TRAP="$version"
    trap 'lsl_restore_if_marked "$RUN_VERSION_FOR_TRAP"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    local rc=0
    if [[ "$SERIAL" != "true" && "${DRY_RUN:-false}" != "true" &&
        " ${to_run[*]} " == *" test "* && " ${to_run[*]} " == *" scan "* ]]; then
        run_stages_overlapped "$version" "${to_run[@]}" || rc=$?
    else
        local stage
        for stage in "${to_run[@]}"; do
            run_stage "$version" "$stage" || {
                rc=$?; break
            }
        done
    fi
    [[ $rc -eq 0 ]] || return $rc
    tag_ok "all selected stages complete"
}

# R2: `test` (fresh stack, GPU 1) runs beside `scan` (scanners). Both only READ the images `build`
# made: test runs them (60-test.sh, `--local-images`) and scan examines them, so `build` runs
# first and alone (owner rule: build once, every check runs against those images).
# fresh-stack-lib.sh's competitor check exempts build/scan.
#
#   pre stages (preflight bump verify build)  serial (+ R7: scenario D right after build, beside scan)
#   test  ||  scan
#   post stages (rehearse tag ...)            serial, only after BOTH branches finished
#
# Both branches always run to completion and every failure is reported, not just the first;
# nothing is killed on failure. `wait <pid>` returns the job's own status (GNU Bash manual,
# "Job Control Builtins"). `--serial` / RELEASE_SERIAL=1 restores the strictly-ordered run.
run_stages_overlapped() {
    local version="$1"; shift
    local -a pre=() chain=() post=()
    local have_test=false have_chain=false stage
    for stage in "$@"; do
        case "$stage" in
            test) have_test=true ;;
            scan)
                chain+=("$stage")
                have_chain=true
                ;;
            *) if $have_test || $have_chain; then post+=("$stage"); else pre+=("$stage"); fi ;;
        esac
    done

    local rc=0 logdir
    logdir="$(ledger_dir "$version")/logs"
    mkdir -p "$logdir"
    COLD_EARLY_PID=""
    for stage in "${pre[@]}"; do
        run_stage "$version" "$stage" || return $?
        if [[ "$stage" == "build" ]]; then start_cold_cache_early "$version" "$logdir"; fi
    done

    tag_log "overlap: test (log: $logdir/test.log) beside ${chain[*]}"

    local test_rc=0 chain_rc=0 test_pid
    if [[ "${JSON_OUT:-false}" == "true" ]]; then
        run_stage "$version" test >"$logdir/test.json" 2>"$logdir/test.log" &
    else
        run_stage "$version" test >"$logdir/test.log" 2>&1 &
    fi
    test_pid=$!

    for stage in "${chain[@]}"; do
        run_stage "$version" "$stage" || {
            chain_rc=$?; break
        }
    done
    # Advisory: rehearse reuses the evidence only if valid, else runs D itself.
    if [[ -n "$COLD_EARLY_PID" ]]; then wait "$COLD_EARLY_PID" || tag_warn "early scenario D exited non-zero (see $logdir/cold-cache.log); rehearse will re-run it"; fi

    wait "$test_pid" || test_rc=$?
    tag_log "test finished (exit $test_rc); its output is in $logdir/test.log"
    tail -n 15 "$logdir/test.log" >&2 || true

    if ((test_rc != 0)); then
        tag_err "test failed (exit $test_rc)"
        rc=$test_rc
    fi
    if ((chain_rc != 0)); then
        tag_err "${chain[*]} failed (exit $chain_rc)"
        ((rc != 0)) || rc=$chain_rc
    fi
    ((rc == 0)) || return $rc

    for stage in "${post[@]}"; do
        run_stage "$version" "$stage" || return $?
    done
}

# R7: Scenario D needs only the built backend image and binds no stock port, so it runs beside
# `scan` instead of inside `rehearse`. Sets COLD_EARLY_PID (a child of THIS shell, so `wait`
# works; not via $(...)). Its failure is advisory here: `rehearse` reuses the evidence only when
# the image ID still matches and the oracle passes, and otherwise runs D itself.
COLD_EARLY_PID=""
start_cold_cache_early() {
    local version="$1" logdir="$2"
    [[ -z "${OT_PATCH_SKIP_REASON:-}" ]] || return 0
    [[ " ${to_run[*]} " == *" rehearse "* ]] || return 0
    local rehearse_key
    if rehearse_key="$(stage_reuse_key "$version" rehearse)" &&
        stage_reused_from "$version" rehearse "$rehearse_key" >/dev/null; then
        return 0
    fi
    tag_log "scenario D starts now, beside scan (log: $logdir/cold-cache.log)"
    RELEASE_VERSION="$version" "$SCRIPT_DIR/65-rehearse.sh" --cold-cache-only "$version" \
        >"$logdir/cold-cache.log" 2>&1 &
    COLD_EARLY_PID=$!
}

# ───────────────────────────────────────────────────────────── arg parsing

COMMAND="${1:-}"
shift || true

SKIP_STAGES=""
ONLY_STAGES=""
FROM_STAGE=""
DRY_RUN=false
JSON_OUT=false
ASSUME_YES=false
PATCH_MODE=false
VERDICT_ONLY=false
SERIAL="${RELEASE_SERIAL:-false}"
if [[ "$SERIAL" == "1" ]]; then SERIAL=true; fi
POSITIONAL=()
# stage -> the reason its failure was accepted. Consulted by run_stage.
declare -A FORCE_REASON=()

while (($# > 0)); do
    case "$1" in
        --skip)
            SKIP_STAGES="$2"; shift 2
            ;;
        --only)
            ONLY_STAGES="$2"; shift 2
            ;;
        --from)
            FROM_STAGE="$2"; shift 2
            ;;
        --dry-run)
            DRY_RUN=true; shift
            ;;
        --json)
            JSON_OUT=true; shift
            ;;
        --yes)
            ASSUME_YES=true; shift
            ;;
        --patch)
            PATCH_MODE=true; shift
            ;;
        # rehearse only: record every criterion from the scenario runs the pipeline's rh-* legs left
        # (65-rehearse.sh --verdict-only), through run_stage so the ledger row is written at HEAD.
        --verdict-only)
            VERDICT_ONLY=true; shift
            ;;
        --serial)
            SERIAL=true; shift
            ;;
        # Recorded exception: build/scan/rehearse the host-arch legs only. Publish and promote
        # refuse a build made this way. Same switch as RELEASE_HOST_ARCH_ONLY=1.
        --host-arch-only)
            export RELEASE_HOST_ARCH_ONLY=1; shift
            ;;
        # Run test, scan and rehearse even when their ledger entry passed on the same content key.
        --no-reuse)
            export RELEASE_NO_REUSE=1; shift
            ;;
        # --force-<stage> "reason". The reason is REQUIRED: an override with no
        # recorded justification is the thing this whole mechanism exists to
        # prevent, so there is deliberately no bare --force.
        --force-*)
            _fstage="${1#--force-}"
            if [[ -z "$(stage_script "$_fstage")" ]]; then
                tag_err "--force-${_fstage}: '${_fstage}' is not a stage"
                exit $EXIT_MISUSE
            fi
            if [[ $# -lt 2 || -z "${2:-}" || "${2:0:1}" == "-" ]]; then
                tag_err "--force-${_fstage} requires a reason: --force-${_fstage} \"why this is acceptable\""
                exit $EXIT_MISUSE
            fi
            FORCE_REASON["$_fstage"]="$2"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        -*)
            tag_err "unknown option: $1"; exit $EXIT_MISUSE
            ;;
        *)
            POSITIONAL+=("$1"); shift
            ;;
    esac
done
export DRY_RUN JSON_OUT ASSUME_YES
if [[ "$VERDICT_ONLY" == "true" && "$COMMAND" != "rehearse" ]]; then
    tag_err "--verdict-only belongs to the rehearse stage: release.sh rehearse <version> --verdict-only"
    exit $EXIT_MISUSE
fi

case "$COMMAND" in
    "" | help | -h | --help)
        usage; exit 0
        ;;
    status) cmd_status "${POSITIONAL[0]:-}" ;;
    reset) cmd_reset "${POSITIONAL[0]:-}" ;;
    explain) cmd_explain "${POSITIONAL[0]:-}" ;;
    run)
        [[ ${#POSITIONAL[@]} -ge 1 ]] || {
            tag_err "run needs a version, e.g. run 0.5.0"; exit $EXIT_MISUSE
        }
        cmd_run "$(ver_normalize "${POSITIONAL[0]}")"
        ;;
    preflight | bump | verify | test | build | scan | rehearse | tag | publish | smoke | promote | finish)
        version="${POSITIONAL[0]:-$(ver_to_version)}"
        version="$(ver_normalize "$version")"
        patch_prepare "$version"
        run_stage "$version" "$COMMAND"
        ;;
    *)
        tag_err "unknown command: $COMMAND"
        usage
        exit $EXIT_MISUSE
        ;;
esac
