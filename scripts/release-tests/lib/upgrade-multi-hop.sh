#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: the multi-source (multi-hop) upgrade dispatcher: one re-exec per source.
# Defines functions only (plus the shared state the phases read); needs the caller's variables and libs.

# The caller runs under these options; restating them lets shellcheck see that errexit is on here.
set -euo pipefail

# ─── Multi-hop dispatcher (issue #783) ─────────────────────────────────────
#
# RE-EXEC per source, never an in-process loop: gr_die is `exit 1` from ~100 call
# sites across the libraries this script sources, so an in-process loop would
# terminate at the first hop that dies -- losing exactly the evidence about the
# OTHER source this feature exists to produce. Making that survivable in-process
# means a subshell per hop, at which point you have re-exec's isolation with none
# of its cleanliness: as_pass/as_fail/as_skip, AC_* token state, TEST_REPORT_FILE,
# the `tee` redirect and PHASE_DIR all need manual per-hop reset, and every one is
# a silent-wrong-answer if missed. Re-exec gets a clean PHASE_DIR, counters, log
# redirect and OT_TEST_IMAGE_TAG for free -- phase_01_build_local_images
# short-circuits on `docker image inspect`, so hop 2 pays only two inspect calls
# for the "already built" fast path.
#
# Guarded by FROM_VERSION being unset: a re-exec'd child always launches with it
# set (below), so this can never recurse. FROM_VERSIONS is cleared on the same
# child invocation -- belt and braces on the identical property.
# Per-hop assertion counts for the roll-up, printed as `P | F | S` (three
# already-separated markdown cells).
#
# Parsed back OUT of the hop's own REPORT.md — the `| PASS | label | detail |`
# rows lib/assertions.sh's as_record appends — and deliberately NOT read from
# as_pass/as_fail/as_skip. Those counters live in the CHILD process; a parent
# that reported them would be reporting its own, permanently zero, which is
# indistinguishable from a hop that asserted nothing. Reading the artifact means
# the number in the roll-up is the number in the hop's report, by construction.
#
# A missing report (a hop that never ran, or died before phase 00 opened it) is
# `- | - | -`, never `0 | 0 | 0`: "no evidence" and "measured zero" are the
# distinction this whole roll-up exists to keep.
_ot_hop_assertion_counts() {
    local report="$1"
    if [[ ! -f "$report" ]]; then
        printf -- '- | - | -'
        return 0
    fi
    local p f s
    p="$(grep -c '^| PASS |' "$report" || true)"
    f="$(grep -c '^| FAIL |' "$report" || true)"
    s="$(grep -c '^| SKIP |' "$report" || true)"
    printf '%s | %s | %s' "${p:-0}" "${f:-0}" "${s:-0}"
}

_ot_dispatch_multi_hop_upgrade() {
    local run_root="$1"; shift
    local -a sources=("$@")
    local -a hop_rc=()
    local -a hop_dir=()
    local src hop rc teardown_rc stop_remaining=0

    if ((ONLY_ROLLBACK == 1)); then
        echo "--only-rollback cannot resume a multi-hop dispatch across ${#sources[@]} sources." >&2
        echo "Pin TEST_ROOT to one hop's own directory and FROM_VERSION to that hop's" >&2
        echo "source, then re-run against that single source directly." >&2
        exit 2
    fi

    mkdir -p "$run_root"
    exec > >(tee -a "$run_root/run.log") 2>&1
    echo "OpenTranscribe Release Test — Scenario B multi-hop (${#sources[@]} sources -> ${TO_VERSION})"
    echo "Sources: ${sources[*]}"
    echo "Started: $(date -Iseconds)"
    echo

    # Hops share one Hub-lookup memo so probing v0.4.0 costs nothing once v0.4.1
    # has already answered for series 0.4, across process boundaries too.
    export OT_HUB_CACHE_DIR="$run_root"

    for src in "${sources[@]}"; do
        hop="$run_root/from-${src}"
        echo -e "\n═══ hop ${src} -> ${TO_VERSION} ═══"
        rc=0
        FROM_VERSION="$src" FROM_VERSIONS='' TEST_ROOT="$hop" OT_HUB_CACHE_DIR="$run_root" \
            "$0" "${ORIGINAL_ARGS[@]}" || rc=$?
        hop_rc+=("$rc")
        hop_dir+=("$hop")
        echo "═══ hop ${src}: rc=${rc} ═══"

        if [[ "$src" != "${sources[-1]}" ]]; then
            # Teardown between hops is mandatory, not hygiene: every scenario
            # deliberately ends with its stack UP on the installer's stock names
            # and ports 5173-5180, so hop N+1's preflight would refuse to start
            # otherwise. Point the cleanup child's TEST_ROOT at a THROWAWAY path,
            # never the hop's own directory -- gr_cleanup's step 4 deletes
            # TEST_ROOT, and the hop's REPORT.md/run.log/snapshots are the
            # evidence this run exists to produce.
            teardown_rc=0
            TEST_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/ot-reltest-hop-cleanup.XXXXXX")" \
                "$0" --cleanup --yes || teardown_rc=$?
            if ((teardown_rc == 0)); then
                gr_wait_for_stock_containers_gone 60 || teardown_rc=$?
            fi
            if ((teardown_rc != 0)); then
                echo "hop ${src}'s teardown would not release the ports -- the remaining hops would fail for a reason that is not about the release; stopping" >&2
                stop_remaining=1
            fi
        fi

        # rc 4 = operator declined the `I UNDERSTAND` prompt; they will decline
        # the next one too. A teardown that will not release its ports means the
        # NEXT hop would fail for a reason unrelated to the release. Every other
        # outcome (0, 1, 2, 3) lets the remaining hops still run: a v0.3.3
        # failure and a v0.4.1 success are two different, both-useful facts.
        if ((rc == 4)); then
            stop_remaining=1
        fi
        ((stop_remaining == 1)) && break
    done

    # Remaining (never-attempted) hops are recorded rc=3 -- "never ran" and "ran
    # and failed" are different facts, and the roll-up must not conflate them.
    while ((${#hop_rc[@]} < ${#sources[@]})); do
        hop_rc+=(3)
        hop_dir+=("$run_root/from-${sources[${#hop_rc[@]} - 1]}")
    done

    # Aggregate precedence 4 -> 2 -> 3 -> 1 -> 0, mirroring 65-rehearse.sh's own
    # scenario aggregation so the result lands correctly in scenario_outcome()
    # there (0=pass, 3|4=not-measured, else=fail) when this whole scenario is one
    # leg of the rehearse stage.
    local agg=0
    for rc in "${hop_rc[@]}"; do
        case "$rc" in
            4)
                agg=4; break
                ;;
            2) ((agg != 4)) && agg=2 ;;
            3) ((agg != 4 && agg != 2)) && agg=3 ;;
            1) ((agg == 0)) && agg=1 ;;
        esac
    done
    RELEASE_TEST_EXIT_CODE="$agg"

    {
        echo "# Upgrade scenario — multi-hop roll-up"
        echo
        echo "Target (TO): $TO_VERSION"
        echo
        echo "| Source | Verdict | rc | PASS | FAIL | SKIP | Report | Note |"
        echo "|---|---|---|---|---|---|---|---|"
        local i verdict counts
        for i in "${!sources[@]}"; do
            case "${hop_rc[$i]}" in
                0) verdict=PASS ;;
                3) verdict=SKIP ;;
                4) verdict=ABORT ;;
                *) verdict=FAIL ;;
            esac
            counts="$(_ot_hop_assertion_counts "${hop_dir[$i]}/REPORT.md")"
            echo "| ${sources[$i]} | $verdict | ${hop_rc[$i]} | ${counts} | ${hop_dir[$i]}/REPORT.md | ${UPGRADE_SOURCE_NOTES[$i]:-} |"
        done
    } >"$run_root/REPORT.md"
    {
        printf 'source\trc\tdir\tnote\n'
        local j
        for j in "${!sources[@]}"; do
            printf '%s\t%s\t%s\t%s\n' "${sources[$j]}" "${hop_rc[$j]}" "${hop_dir[$j]}" "${UPGRADE_SOURCE_NOTES[$j]:-}"
        done
    } >"$run_root/hops.tsv"

    echo
    echo "Done. Roll-up report: $run_root/REPORT.md"
    exit "$RELEASE_TEST_EXIT_CODE"
}
