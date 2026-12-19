#!/bin/bash
# Sourced by run-integration-tests.sh: T4 tail phases, D4 argv recording, the gate's verdict helpers.
# Uses that script's run_phase, PYTEST_PY, SCRIPT_DIR and PROJECT_ROOT.

# Exit code from the phase lists: failed (1) over harness failure (70) over NOT MEASURED (4) over 0.
gate_exit_code() {
    if ((${#FAILED_PHASES[@]})); then
        echo 1
    elif ((${#HARNESS_PHASES[@]})); then
        echo 70
    elif ((${#SKIPPED_PHASES[@]})); then
        echo 4
    else echo 0; fi
}

# A lane subshell loses array appends, so it reports its phase lists through files in DIR.
lane_save() {
    printf '%s\n' "${FAILED_PHASES[@]}" >"$1/failed"
    printf '%s\n' "${SKIPPED_PHASES[@]}" >"$1/skipped"
    printf '%s\n' "${HARNESS_PHASES[@]}" >"$1/harness"
}
lane_load() {
    local _l
    while IFS= read -r _l; do [ -n "$_l" ] && FAILED_PHASES+=("$_l"); done <"$1/failed" || true
    while IFS= read -r _l; do [ -n "$_l" ] && SKIPPED_PHASES+=("$_l"); done <"$1/skipped" || true
    while IFS= read -r _l; do [ -n "$_l" ] && HARNESS_PHASES+=("$_l"); done <"$1/harness" || true
}

#: T4: the stack-independent tail phases. They read no live service (parity compares installed
#: packages, the rest are static or collect-only), so with a complete stack they run beside the
#: live integration lane at nice 10 instead of after it. Phase titles are unchanged. Allow-list
#: policed by tests/unit/test_gate_t4_background_phases.py (STACK_INDEPENDENT_PHASES).
t4_stack_independent_phases() {
    run_phase "Dependency parity: venv vs container" \
        "$PROJECT_ROOT/scripts/guards/check-dependency-parity.sh"
    run_phase "DB session lifetime (no transaction across slow work)" \
        python3 "$PROJECT_ROOT/scripts/guards/audit-session-lifetime.py" "$PROJECT_ROOT/backend/app"

    run_phase "Collection determinism (two processes, same test ids)" \
        bash -c '
            set -uo pipefail
            a=$(mktemp) && b=$(mktemp)
            trap "rm -f $a $b" EXIT
            "'"$PYTEST_PY"'" -m pytest --collect-only -q -o addopts= -p no:cacheprovider -p no:testmon -p no:stepwise \
                2>/dev/null | grep "::" | sort > "$a" &
            pid_a=$!
            "'"$PYTEST_PY"'" -m pytest --collect-only -q -o addopts= -p no:cacheprovider -p no:testmon -p no:stepwise \
                2>/dev/null | grep "::" | sort > "$b" &
            pid_b=$!
            # Wait on both regardless of order, and do not let a crashed collector look like an
            # empty-but-equal pair — the emptiness check below is the backstop for that.
            wait "$pid_a" || true
            wait "$pid_b" || true
            if [[ ! -s $a || ! -s $b ]]; then
                # BOTH, now that they run concurrently: one collector dying leaves an empty file,
                # and two empty files diff clean. "Identical" over nothing is the silent-skip trap
                # wearing a determinism check as a hat.
                echo "collected nothing — a probe did not run (a=$(wc -l < "$a") b=$(wc -l < "$b"))" >&2
                exit 1
            fi
            if ! diff -u "$a" "$b" > /tmp/ot-collection-diff.txt; then
                echo "Test ids differ between two collections of the SAME tree." >&2
                echo "Under -n auto this makes xdist abort the whole run. First 20 lines:" >&2
                head -20 /tmp/ot-collection-diff.txt >&2
                exit 1
            fi
            echo "$(wc -l < "$a") test ids, identical across both collections"
        '

    run_phase "Mutation ratchet (last run vs baselines)" \
        env OT_MUTATION_OUT_DIR="${OT_MUTATION_OUT_DIR:-$(mutation_evidence_dir "$PROJECT_ROOT")}" \
        "$PROJECT_ROOT/scripts/test/run-mutation-tests.sh" --check-baseline
}

#: The main checkout's .mutation/, where the operator's 30-90 minute runs leave their evidence.
#: run-mutation-tests.sh defaults to the CURRENT checkout's .mutation/, which in a linked worktree
#: is empty, so a gate run from one checked 0 of 10 modules. Reading the main checkout's
#: evidence is sound: each .meta binds its log to the source and test hashes, and a log that does
#: not match this tree is NOT MEASURED, never a pass.
mutation_evidence_dir() {
    local common
    common=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) ||
        {
            echo "$1/.mutation"; return 0
        }
    echo "$(dirname "$common")/.mutation"
}

# D4: record each pytest phase's argv beside its junit XML so the fix-loop replay helper can replay
# it for the failed node ids only (a fix-loop aid, never evidence). Values of NAME=value words
# whose name looks secret are written as NAME=@ENV and re-read from the environment at replay.
record_phase_argv() {
    local a x="" w
    for a in "$@"; do
        case "$a" in --junitxml=*) x="${a#--junitxml=}" ;; esac
    done
    [ -n "$x" ] || return 0
    : >"$x.argv"
    for a in "$@"; do
        w="$a"
        if [[ "$a" =~ ^([A-Za-z_][A-Za-z0-9_]*)=.*$ ]] && [[ "${BASH_REMATCH[1]}" =~ (PASSWORD|TOKEN|SECRET|KEY) ]]; then
            w="${BASH_REMATCH[1]}=@ENV"
        fi
        printf '%s\n' "$w" >>"$x.argv"
    done
}
