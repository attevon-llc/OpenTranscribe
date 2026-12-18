#!/usr/bin/env bash
# How a mutation run RECORDS its evidence: the summary block appended to <key>.log and the <key>.meta
# sidecar (see EVIDENCE in run-mutation-tests.sh, whose check_baseline is the only reader). Sourced by
# run-mutation-tests.sh, which supplies BACKEND, MUTANTS_ROOT, OUT_DIR, REPO_ROOT, SCRIPT_DIR, VENV_BIN,
# MODULE_PATH and MODULE_TESTS.

SUMMARY_BEGIN="=== OT-MUTATION-SUMMARY BEGIN"
SUMMARY_END="=== OT-MUTATION-SUMMARY END"

sha_of_file() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

module_source_sha() { sha_of_file "$BACKEND/${MODULE_PATH[$1]}"; }

# One hash over the CONTENT of every selected test file. It has to be content and not the
# file LIST: the case that was live here is a test file that gained a test after the run
# (d8df6b6c added the verify_token exp/essential test that security's own baseline note says
# closed a gap), which leaves the list identical and the measurement obsolete.
module_tests_sha() {
    local key=$1 f h acc=""
    for f in ${MODULE_TESTS[$key]}; do
        h=$(sha_of_file "$BACKEND/$f")
        [[ -n "$h" ]] || {
            printf 'MISSING:%s' "$f"; return 1
        }
        acc+="$f $h"$'\n'
    done
    printf '%s' "$acc" | sha256sum | cut -d' ' -f1
}

# Read one key out of a .meta. Deliberately NOT `source`: a meta is generated data, and
# sourcing generated data executes it.
meta_value() { sed -n "s/^$2=//p" "$1" 2>/dev/null | tail -1; }

# mutmut's own status vocabulary (mutmut/__main__.py: emoji_by_status). Read from the log
# rather than from `mutmut results`, and that is not interchangeable: `mutmut results` prints
# only the mutants it has something to complain about — for spans it listed the 10 survivors
# and NONE of the 196 killed — so a "total" taken from it is really "survivors + unchecked" and
# would move with the finding it is supposed to bound.
declare -A STATUS_BY_EMOJI=(
    ["🎉"]=killed ["🙁"]=survived ["🫥"]="no tests" ["⏰"]=timeout
    ["🤔"]=suspicious ["🔇"]=skipped ["🧙"]="caught by type check"
    ["💥"]=segfault ["🛑"]=interrupted ["?"]="not checked"
)

# Append the summary block to $log and write $key.meta.
#
# The body is `mutmut run`'s own end-of-run list, which is inside the tee and carries EVERY
# mutant of the module. The last progress line carries mutmut's independent tally of the same
# run; both go into the marker so the checker can compare them. This function only records —
# every judgement is check_baseline's, so there is one place to read for what makes a run
# admissible.
#
# Deliberately callable without a 30-90 minute run: point it at a recorded log and it produces
# the same artifacts, which is how the guards downstream are tested at all.
finalize_run_evidence() {
    local key=$1 log=$2 coverage=$3 stale=$4 lowcov=$5
    local dotted esc plain body total survived notchecked timeouts suspicious tsha prog run_total run_surv
    local other other_total="" other_surv=""
    dotted="${MODULE_PATH[$key]%.py}"
    dotted="${dotted//\//.}"
    esc="${dotted//./[.]}"

    plain=$(tr '\r' '\n' <"$log" | sed $'s/\033\\[[0-9;]*m//g')
    body=$(printf '%s\n' "$plain" |
        awk '/^Mutant results$/ {f = 1} f' |
        grep -E "^[^[:space:]]+[[:space:]]+${esc}[.][^[:space:]]+[[:space:]]*$" |
        while read -r emoji name _; do
            [[ -n "${STATUS_BY_EMOJI[$emoji]:-}" ]] || continue
            printf '%s: %s\n' "$name" "${STATUS_BY_EMOJI[$emoji]}"
        done | sort -u)
    total=$(printf '%s' "$body" | grep -c . || true)
    survived=$(printf '%s' "$body" | grep -c ': survived$' || true)
    notchecked=$(printf '%s' "$body" | grep -c ': not checked$' || true)
    timeouts=$(printf '%s' "$body" | grep -c ': timeout$' || true)
    suspicious=$(printf '%s' "$body" | grep -c ': suspicious$' || true)

    # mutmut's own counter: "<processed>/<all mutants>  🎉 k 🫥 n  ⏰ t  🤔 s  🙁 v  🔇 sk  🧙 c"
    prog=$(printf '%s\n' "$plain" | grep -oE '[0-9]+/[0-9]+ +🎉 [0-9]+.*🙁 [0-9]+' | tail -1)
    run_total=$(sed -n 's|^\([0-9]*\)/.*|\1|p' <<<"$prog")
    run_surv=$(sed -n 's/.*🙁 \([0-9]*\).*/\1/p' <<<"$prog")
    # That counter covers EVERY module's verdicts in mutants/, not just this run's glob, so a module
    # measured after another one in the same cache counted both and read as "not one run"
    # (lib/mutation_counter_scope.py has the measurement). Take the other modules' share out. If it
    # cannot be read, the raw counter stays and check_baseline refuses the run: fail closed.
    other=$("$VENV_BIN/python" "$(dirname "${BASH_SOURCE[0]}")/mutation_counter_scope.py" \
        --mutants-root "$MUTANTS_ROOT" --pyproject "$BACKEND/pyproject.toml" \
        --module-path "${MODULE_PATH[$key]}") || other=""
    read -r other_total other_surv <<<"$other"
    if [[ "$run_total" =~ ^[0-9]+$ && "$run_surv" =~ ^[0-9]+$ &&
        "$other_total" =~ ^[0-9]+$ && "$other_surv" =~ ^[0-9]+$ ]]; then
        run_total=$((run_total - other_total))
        run_surv=$((run_surv - other_surv))
    fi

    {
        echo "$SUMMARY_BEGIN key=$key path=${MODULE_PATH[$key]} ==="
        [[ -n "$body" ]] && printf '%s\n' "$body"
        echo "$SUMMARY_END key=$key mutants=$total survived=$survived not_checked=$notchecked" \
            "run_mutants=${run_total:-?} run_survived=${run_surv:-?}" \
            "other_files_mutants=${other_total:-?} other_files_survived=${other_surv:-?} ==="
    } >>"$log"
    report_survivor_locations "$key" "$log" # after END: check_baseline never reads past it

    tsha=$(module_tests_sha "$key" || true)
    {
        echo "schema=1"
        echo "module=$key"
        echo "path=${MODULE_PATH[$key]}"
        echo "run_at=$(date -Is)"
        echo "git_commit=$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
        echo "source_sha=$(module_source_sha "$key")"
        echo "tests_sha=$tsha"
        echo "tests_list_sha=$(printf '%s' "${MODULE_TESTS[$key]}" | sha256sum | cut -c1-16)"
        for f in ${MODULE_TESTS[$key]}; do
            echo "test_file=$f $(sha_of_file "$BACKEND/$f")"
        done
        echo "coverage=$coverage"
        echo "stale_cache=$stale"
        echo "low_coverage=$lowcov"
        echo "mutants=$total"
        echo "survived=$survived"
        echo "not_checked=$notchecked"
        echo "run_mutants=${run_total:-}"
        echo "run_survived=${run_surv:-}"
        echo "other_files_mutants=${other_total:-}"
        echo "other_files_survived=${other_surv:-}"
        echo "timeouts=$timeouts"
        echo "suspicious=$suspicious"
        echo "isolation=${OT_MUTATION_ISOLATION:-none}"
        echo "parallel_jobs=${OT_MUTATION_PARALLEL_JOBS:-1}"
        echo "max_children=${OT_MUTATION_MAX_CHILDREN:-default}"
        # LAST, always: a reader that finds this line knows every line above it was written.
        echo "completed=1"
    } >"$OUT_DIR/$key.meta"
}
