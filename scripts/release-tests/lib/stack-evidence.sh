#!/bin/bash
# Sourced by scenario-targeting.sh (so by guardrails.sh). A rehearsal scenario's stack evidence:
# what is saved before any teardown, and what a teardown between scenarios keeps.
#
# Rehearsal run 2 (2026-12-10): the engine served nothing in Scenario A and stopped in Scenario C,
# and nobody could say why. No engine log was saved, and 65-rehearse.sh's teardown then deleted
# A's and C's whole TEST_ROOT, REPORT.md included, so "read the REPORT.md under its TEST_ROOT"
# pointed at a directory that no longer existed.
#
# Not ac_dump_failure_diagnostics (api-client.sh): that tails a few workers to the log for ONE
# failed file. Not scripts/bench/perf/load/tools/capture_logs.sh: it resolves each service through
# stack-target.sh (the dev stack's resolver) and keeps one container per service.

#: Log lines kept per container; a whole scenario's engine log fits well inside it.
GR_DIAG_LOG_LINES="${GR_DIAG_LOG_LINES:-20000}"

# gr_capture_stack_diagnostics
#   `docker ps -a` of the scenario's compose project (GR_SCENARIO_PROJECT), each container's state
#   and its log (every container, running or exited, so a crashed engine is captured too), into
#   $TEST_ROOT/diagnostics/. Registered by gr_preflight as an EXIT check, so it runs on every exit
#   of a scenario run, pass or fail, while the stack is still up (scenarios end with it up; the
#   orchestrator tears down afterwards). Never fails the run: evidence is best effort.
gr_capture_stack_diagnostics() {
    local project="${GR_SCENARIO_PROJECT:-}" dir names name
    [[ -n "$project" && -n "${TEST_ROOT:-}" && -d "${TEST_ROOT:-}" ]] || return 0
    names="$(docker ps -a --filter "label=com.docker.compose.project=${project}" \
        --format '{{.Names}}' 2>/dev/null)" || return 0
    [[ -n "$names" ]] || return 0
    dir="$TEST_ROOT/diagnostics"
    mkdir -p "$dir" || return 0
    docker ps -a --filter "label=com.docker.compose.project=${project}" \
        --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}' >"$dir/ps.txt" 2>&1 || true
    # Name, project and published host ports, read while the stack is up: the stock chain's
    # stock-install-on-stock-ports criterion is judged from this file (65-rehearse.sh).
    docker ps -a --filter "label=com.docker.compose.project=${project}" \
        --format '{{.Names}}\t{{.Label "com.docker.compose.project"}}\t{{.Ports}}' >"$dir/published.tsv" 2>&1 || true
    : >"$dir/state.txt"
    while IFS= read -r name; do
        [[ -n "$name" ]] || continue
        docker inspect "$name" --format \
            '{{.Name}} state={{.State.Status}} exit={{.State.ExitCode}} restarts={{.RestartCount}} oom={{.State.OOMKilled}} error={{.State.Error}}' \
            >>"$dir/state.txt" 2>&1 || true
        docker logs --timestamps --tail "$GR_DIAG_LOG_LINES" "$name" >"$dir/${name}.log" 2>&1 || true
    done <<<"$names"
    gr_log "saved docker ps -a, state and logs of project ${project} to $dir"
    return 0
}

# gr_remove_worktrees_under ROOT
#   Unregisters (and deletes) every git worktree of the repo whose path is ROOT or under it.
#   Matching is by path prefix only, so a worktree this scenario did not create is never
#   touched. A registration whose directory is already gone is dropped too (`worktree remove
#   --force` handles that). Never fails: it runs from EXIT traps and cleanup.
gr_remove_worktrees_under() {
    local root="$1" repo="${REPO_ROOT:-${GR_REPO_ROOT:-}}" wt
    [[ -n "$repo" && -n "$root" ]] || return 0
    root="${root%/}"
    while IFS= read -r wt; do
        case "$wt" in
            "worktree $root" | "worktree $root"/*)
                git -C "$repo" worktree remove --force "${wt#worktree }" >/dev/null 2>&1 || true
                ;;
        esac
    done < <(git -C "$repo" worktree list --porcelain 2>/dev/null || true)
    return 0
}

# gr_remove_test_root DIR
#   gr_cleanup's last removal. Normally the whole run root. With OT_RELEASE_TEST_KEEP_EVIDENCE=1
#   (65-rehearse.sh's teardown between scenarios) only `install/` goes, the installed tree that
#   holds the multi-GB model copies; REPORT.md, run.log, diagnostics/ and the phase ledger stay.
gr_remove_test_root() {
    if [[ "${OT_RELEASE_TEST_KEEP_EVIDENCE:-0}" == "1" ]]; then
        gr_log "keeping the evidence under $1; removing $1/install"
        rm -rf -- "$1/install"
        return 0
    fi
    gr_log "removing $1"
    rm -rf -- "$1"
}
