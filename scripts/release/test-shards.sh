#!/bin/bash
# Sourced by 60-test.sh when OT_TEST_SHARDS is 2 or 4: leg 2a on several isolated --fresh stacks at
# once instead of one, each on its own port block (scripts/lib/port-blocks.sh, test-1..test-4) and
# its own GPU slot (scripts/lib/gpu-slots.sh). OT_TEST_SHARDS=1 (the default) never sources this file.
#
# The work is split, not repeated: every test runs on exactly one shard.
#   k=4  s1 wizard e2e, backend gate (every phase, live lane group 1/2), frontend check
#        s2 e2e chat, live integration lane group 2/2
#        s3 e2e phase 1 group 1/2, e2e visual
#        s4 e2e phase 1 group 2/2, auth e2e (LDAP, Keycloak)
#   k=2  s1 = s1 + s3, s2 = s2 + s4
#
# No browser may run while any shard changes the host's network: every container start or stop and
# every `docker network create` makes Chromium abort in-flight requests (net::ERR_NETWORK_CHANGED,
# scripts/lib/host_churn.py), and the backend gate does both. So the shards run in lock-step
# phases, each closed by a barrier every shard reaches (test_shard_barrier):
#   up         every stack starts (churn); no browser runs until all are up
#   browser    the browser steps that start nothing: wizard, e2e-* (all shards at once)
#   churn      the backend gate steps (all shards at once; no browser anywhere)
#   exclusive  auth e2e, which starts its own stack AND drives a browser: alone on the host
# The stacks are torn down only after every shard has ended, so after the last browser step.
# Before a phase with a browser the shard waits for the host to settle (test_shard_settle): the
# browser runners refuse while another project created a network in the last two minutes.
# A shard that exits early counts as arrived (its exit marker), so it never hangs the others; a
# barrier that times out (OT_TEST_SHARD_BARRIER_TIMEOUT, default 4 h) is a `barrier-<phase> 1`
# step, which fails the stage; the shard then runs its remaining steps anyway.
# The slices travel by environment (run-dev-tests.sh calls the runners with fixed flags):
# GATE_LIVE_SPLIT / GATE_PHASES (scripts/lib/gate-shard.sh), E2E_SPLIT / E2E_PHASES (run-e2e.sh).
#
# Proof that the split lost nothing: the split phases write node-id manifests, and
# scripts/guards/check_shard_coverage.py must find every test of the unsplit collection in exactly
# one shard, or `integration-gate` fails with its finding. The e2e phase-1 skip ceiling is applied
# to the shards' skips together. Every shard records its running images and each must equal
# legs.tsv. All shards always run to the end; nothing is killed (a failing shard is reported).
#
# Each shard's stack takes one slot of a card (scripts/lib/gpu_slots.py header). An `own` slot
# runs the engine profile the card picks; a `lazy` slot (the A6000's third, owner decision
# 2026-12-20) runs the lazy profile with its neighbours reserved, from `gpu_slots.py slot-env`
# (fresh_stack_up). On this host k=4 is GPU 2 own, own, GPU 1 own, GPU 2 lazy: the A6000's pinned
# profile still runs on two shards.
#
# Environment (all optional):
#   OT_TEST_SHARD_CARDS   one card per shard, e.g. "1 2 2 2" (default: the booked cards in
#                         OT_GPU_BOOKED, each repeated by its slot count: GPU 1 one, the 48 GB
#                         GPU 2 three, two own and one lazy)
#   OT_TEST_SHARD_KINDS   each shard's slot kind, own or lazy, as the pipeline grants them (default:
#                         a card's n-th shard takes its n-th slot, own slots first)
#   OT_TEST_DURATIONS_DIR pytest-split durations (default .test-matrix/durations, untracked)
#   OT_PIPELINE_RUN_ID    sibling identity for the competitor check (default: derived per run)

# test_shards_cards <k>: one `<card>:<kind>` slot per shard, from OT_TEST_SHARD_CARDS and
# OT_TEST_SHARD_KINDS or from the booked cards' layouts.
test_shards_cards() {
    local k="$1" card kind i cards=() kinds=() layout=()
    local -A seen=() layouts=()
    # shellcheck source=scripts/lib/gpu-slots.sh
    source "$REPO_ROOT/scripts/lib/gpu-slots.sh"
    if [[ -n "${OT_TEST_SHARD_CARDS:-}" ]]; then
        read -r -a cards <<<"$OT_TEST_SHARD_CARDS"
        read -r -a kinds <<<"${OT_TEST_SHARD_KINDS:-}"
        if ((${#kinds[@]} && ${#kinds[@]} != ${#cards[@]})); then
            echo "OT_TEST_SHARD_KINDS names ${#kinds[@]} slot(s) for ${#cards[@]} card(s): ${kinds[*]}" >&2
            return 1
        fi
        if ((${#kinds[@]} == 0)); then
            # A card's first shard takes its first slot, always own; a later one needs its layout.
            for card in "${cards[@]}"; do
                i="${seen[$card]:-0}"
                seen[$card]=$((i + 1))
                if ((i == 0)); then
                    kinds+=(own)
                    continue
                fi
                if [[ -z "${layouts[$card]:-}" ]]; then
                    layouts[$card]="$(gpu_slots_layout "$card")" ||
                        { echo "GPU ${card}: its slot layout could not be read (gpu_slots.py layout)" >&2 && return 1; }
                fi
                read -r -a layout <<<"${layouts[$card]}"
                kinds+=("${layout[i]:-own}")
            done
        fi
    else
        local booked="${OT_GPU_BOOKED:-1}"
        local out
        for card in ${booked//,/ }; do
            out="$(gpu_slots_layout "$card" 2>/dev/null)" || continue
            read -r -a layout <<<"$out"
            for kind in "${layout[@]}"; do
                cards+=("$card")
                kinds+=("$kind")
            done
        done
    fi
    if ((${#cards[@]} < k)); then
        echo "only ${#cards[@]} GPU slot(s) for ${k} shards (cards: ${cards[*]:-none}; OT_GPU_BOOKED=${OT_GPU_BOOKED:-1})" >&2
        return 1
    fi
    for ((i = 0; i < k; i++)); do
        printf '%s:%s ' "${cards[i]}" "${kinds[i]}"
    done
    echo
}

# test_shard_plan <k> <i>: the steps shard <i> runs, in order (phase by phase, see the header).
test_shard_plan() {
    case "$1/$2" in
        4/1) echo "wizard backend-all" ;;
        4/2) echo "e2e-chat backend-live" ;;
        4/3) echo "e2e-p1-visual" ;;
        4/4) echo "e2e-p1 auth" ;;
        2/1) echo "wizard e2e-p1-visual backend-all" ;;
        2/2) echo "e2e-p1-chat backend-live auth" ;;
    esac
}

# Phases in run order; each but the last ends at a barrier of every shard.
TEST_SHARD_PHASES=(browser churn exclusive)

# test_shard_step_phase <step>: browser (drives a browser, starts nothing), churn (starts or stops
# containers or networks, no browser) or exclusive (both: must have the host to itself).
test_shard_step_phase() {
    case "$1" in
        wizard | e2e-*) echo browser ;;
        backend-*) echo churn ;;
        auth) echo exclusive ;;
        *) echo "test_shard_step_phase: unknown step '$1'" >&2 && return 1 ;;
    esac
}

# test_shard_barrier <k> <i> <dir> <name>: mark shard <i> at barrier <name>, then wait until every
# shard is there or has exited (the exit.s<j> marker test_shards_main writes when a shard ends).
# A timeout records `barrier-<name> 1` in the steps file and returns 1.
test_shard_barrier() {
    local k="$1" i="$2" dir="$3" name="$4" bdir="${3%/*}/barriers" j missing
    local deadline=$((SECONDS + ${OT_TEST_SHARD_BARRIER_TIMEOUT:-14400}))
    mkdir -p "$bdir"
    : >"$bdir/${name}.s${i}"
    while true; do
        missing=""
        for ((j = 1; j <= k; j++)); do
            [[ -e "$bdir/${name}.s${j}" || -e "$bdir/exit.s${j}" ]] || missing+=" s${j}"
        done
        [[ -z "$missing" ]] && return 0
        if ((SECONDS >= deadline)); then
            echo "shard ${i}: barrier '${name}' timed out waiting for${missing}" >&2
            echo "barrier-${name} 1" >>"$dir/steps"
            return 1
        fi
        sleep 0.5
    done
}

# test_shard_settle: wait (bounded, OT_TEST_SHARD_SETTLE_TIMEOUT, default 600 s) until no other
# project changed the host's network in host_churn.py's window. Never fails by itself: past the
# bound the browser runner's own guard (host-churn-guard.sh) refuses and records NOT MEASURED.
test_shard_settle() {
    local deadline=$((SECONDS + ${OT_TEST_SHARD_SETTLE_TIMEOUT:-600})) out
    until out="$(python3 scripts/lib/host_churn.py --exclude-project "$ST_PROJECT" --cause-check 2>&1)"; do
        if ((SECONDS >= deadline)); then
            echo "host still churning after ${OT_TEST_SHARD_SETTLE_TIMEOUT:-600} s; the browser runner's guard decides: ${out}" >&2
            return 0
        fi
        sleep 5
    done
}

# test_shard_step <k> <i> <name> <step> <steps-file>: run one step on shard <i>'s stack and append
# `<step> <rc>` to <steps-file>. The step's own output stays on stdout (the shard log): only the
# record goes to the file, which the verdict parses line by line.
test_shard_step() {
    local k="$1" i="$2" name="$3" step="$4" steps_file="$5" rc=0 durations="${OT_TEST_DURATIONS_DIR:-.test-matrix/durations}"
    local -a backend=(--backend-only) e2e=(--e2e-only --all-overlays)
    local arg
    for arg in "${GATE_ARGS[@]}"; do
        [[ "$arg" == --e2e-only ]] || backend+=("$arg")
    done
    case "$step" in
        wizard)
            ./scripts/test/e2e/run-e2e-first-run.sh || rc=$?
            fresh_stack_complete_first_run
            ;;
        backend-all)
            GATE_LIVE_SPLIT="1/2" GATE_DURATIONS_PATH="$durations/integration-live.json" \
                ./scripts/test/run-dev-tests.sh "${backend[@]}" || rc=$?
            ;;
        backend-live)
            GATE_PHASES=live-integration GATE_LIVE_SPLIT="2/2" GATE_DURATIONS_PATH="$durations/integration-live.json" \
                ./scripts/test/run-dev-tests.sh --backend-only --all-overlays || rc=$?
            ;;
        e2e-*)
            local phases="${step#e2e-}" group="$i"
            ((k == 4)) && group=$((i - 2))
            phases="${phases//-/ }"
            phases="${phases//p1/phase1}"
            if [[ " $phases " == *" phase1 "* ]]; then
                E2E_PHASES="$phases" E2E_SPLIT="${group}/2" E2E_DURATIONS_PATH="$durations/e2e-phase1.json" \
                    ./scripts/test/run-dev-tests.sh "${e2e[@]}" || rc=$?
            else
                E2E_PHASES="$phases" ./scripts/test/run-dev-tests.sh "${e2e[@]}" || rc=$?
            fi
            ;;
        auth)
            ./scripts/test/run-auth-e2e.sh --fresh "$name" --cleanup --skip-pki || rc=$?
            ;;
    esac
    echo "$step $rc" >>"$steps_file"
}

# test_shard_run <k> <i> <card>:<kind> <offset> <dir>: bring shard <i>'s stack up and run its steps.
# Writes <dir>/up (the reason, empty when up), <dir>/images (pass|fail|not-measured<TAB>detail) and
# <dir>/steps (`<step> <rc>` lines). Runs in a background subshell of 60-test.sh.
test_shard_run() {
    local k="$1" i="$2" card="${3%%:*}" offset="$4" dir="$5" name step why
    name="${FRESH_NAME}-s${i}"
    : >"$dir/up"
    : >"$dir/steps"
    export GPU_DEVICE_ID="$card" ENGINE_GPU_DEVICE_ID="$card"
    # The slot's kind: fresh_stack_up gives a lazy slot's engine its profile and reservation.
    export FRESH_STACK_ENGINE_SLOT="${3#*:}"
    export OT_ARTIFACTS_DIR="$REPO_ROOT/$dir/artifacts"
    unset GATE_ARTIFACT_DIR E2E_ARTIFACT_DIR
    # Only the shard that runs the wizard e2e keeps the wizard pending (issue #1366).
    if [[ " $(test_shard_plan "$k" "$i") " == *" wizard "* ]]; then
        export FRESH_STACK_DEFER_FIRST_RUN=1
    else
        export FRESH_STACK_DEFER_FIRST_RUN=0
    fi
    local -a start_flags
    read -r -a start_flags <<<"$OT_GATE_START_FLAGS"
    if ! fresh_stack_up "$name" "$offset" ${OVERLAY_FLAGS[@]+"${OVERLAY_FLAGS[@]}"} "${start_flags[@]}"; then
        echo "shard ${i}: could not start '${name}' (offset +${offset}, GPU ${card}, ${FRESH_STACK_ENGINE_SLOT} slot)" >"$dir/up"
        return
    fi
    if ! st_target --fresh "$name" || ! st_require schema-head code=bind healthy; then
        echo "shard ${i}: stack-target refused '${name}'" >"$dir/up"
        return
    fi
    if ! why="$(fresh_stack_preflight_after "$name" 2>&1)"; then
        echo "shard ${i}: preflight: ${why}" >"$dir/up"
        return
    fi
    if ! python3 scripts/test/stack-images.py record --project "$ST_PROJECT" --out "$dir/tested-images.tsv" >&2; then
        printf 'not-measured\tshard %s: could not list the running images of %s\n' "$i" "$ST_PROJECT" >"$dir/images"
    elif ! why="$(tested_images_are_built_legs "$LEGS_FILE" "$dir/tested-images.tsv" "$HOST_ARCH")"; then
        printf 'fail\tshard %s does not run the built legs: %s\n' "$i" "$why" >"$dir/images"
    else
        printf 'pass\t\n' >"$dir/images"
    fi
    local phase steps=()
    test_shard_barrier "$k" "$i" "$dir" up || true
    for phase in "${TEST_SHARD_PHASES[@]}"; do
        steps=()
        for step in $(test_shard_plan "$k" "$i"); do
            [[ "$(test_shard_step_phase "$step")" == "$phase" ]] && steps+=("$step")
        done
        [[ "$phase" == churn || ${#steps[@]} -eq 0 ]] || test_shard_settle
        for step in ${steps[@]+"${steps[@]}"}; do
            test_shard_step "$k" "$i" "$name" "$step" "$dir/steps"
        done
        [[ "$phase" == "${TEST_SHARD_PHASES[-1]}" ]] || test_shard_barrier "$k" "$i" "$dir" "$phase" || true
    done
    if [[ " $(test_shard_plan "$k" "$i") " == *" auth "* ]] &&
        ! python3 scripts/test/stack-images.py record --project "$ST_PROJECT" --out "$dir/tested-images.after-auth.tsv" >&2; then
        echo "auth-images 1" >>"$dir/steps"
    elif [[ -f "$dir/tested-images.after-auth.tsv" ]] &&
        ! tested_images_are_built_legs "$LEGS_FILE" "$dir/tested-images.after-auth.tsv" "$HOST_ARCH" >/dev/null; then
        echo "auth-images 1" >>"$dir/steps"
    fi
}

# test_shards_coverage <root> <manifest> [<more manifest names>]: the exactly-once proof for one split
# phase, over every shard that wrote <manifest>. Prints the finding; returns 1 on a gap or overlap.
test_shards_coverage() {
    local root="$1" manifest="$2" full="" shards=() f
    for f in "$root"/s*/artifacts/*/"$manifest"; do
        [[ -f "$f" ]] && shards+=("$f")
    done
    for f in "$root"/s*/artifacts/*/"${manifest%.manifest}.full.manifest"; do
        [[ -f "$f" ]] || continue
        if [[ -z "$full" ]]; then
            full="$f"
        elif ! cmp -s "$full" "$f"; then
            echo "${manifest}: the shards collected different unsplit sets (${full} vs ${f})"
            return 1
        fi
    done
    if [[ -z "$full" || ${#shards[@]} -ne 2 ]]; then
        echo "${manifest}: expected 2 shard manifests and a reference, found ${#shards[@]} and ${full:-none}"
        return 1
    fi
    python3 scripts/guards/check_shard_coverage.py --full "$full" "${shards[@]}" 2>&1
}

# test_shards_e2e_skips <root>: phase 1's skips summed over its shards, against the phase's ceiling.
test_shards_e2e_skips() {
    local ceiling
    ceiling="${E2E_SKIP_CEILING:-$(sed -n 's/^E2E_SKIP_CEILING="\${E2E_SKIP_CEILING:-\([0-9]*\)}".*/\1/p' scripts/test/e2e/run-e2e.sh)}"
    python3 - "$ceiling" "$1"/s*/artifacts/e2e/e2e-phase1.xml <<'PY'
import sys
import xml.etree.ElementTree as ET

ceiling, files = int(sys.argv[1]), sys.argv[2:]
total = 0
for path in files:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        print(f"e2e phase 1: unreadable {path}: {exc}")
        sys.exit(1)
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total += sum(int(s.get("skipped", 0)) for s in suites)
if len(files) != 2 or total > ceiling:
    print(f"e2e phase 1: {total} skipped over {len(files)} shard report(s), ceiling {ceiling}")
    sys.exit(1)
print(f"e2e phase 1: {total} skipped over both shards (ceiling {ceiling})")
PY
}

# test_shards_main <k>: the whole sharded stage. Records every criterion of the `test` stage and
# exits like the single-stack path (0 pass, 1 failures, 3 precondition unmet).
test_shards_main() {
    local k="$1" root=".release/${VERSION}/shards" i cards offsets=() done_pid
    local -a card_list
    local -A shard_of=()
    [[ "$k" == 2 || "$k" == 4 ]] || fail_precondition "OT_TEST_SHARDS must be 1, 2 or 4, got '${k}'" \
        "OT_TEST_SHARDS=4 ./scripts/release/release.sh test ${VERSION}"
    cards="$(test_shards_cards "$k" 2>&1)" || fail_precondition "shards: ${cards}" \
        "book more GPU slots (OT_GPU_BOOKED) or run fewer shards (OT_TEST_SHARDS=2 or 1)"
    read -r -a card_list <<<"$cards"
    # shellcheck source=scripts/lib/port-blocks.sh
    source "$REPO_ROOT/scripts/lib/port-blocks.sh"
    for ((i = 1; i <= k; i++)); do
        offsets[i]="$(port_block_offset "test-${i}")" ||
            fail_precondition "no port block test-${i} (scripts/lib/port_blocks.py)" "python3 scripts/lib/port_blocks.py check"
    done
    export OT_PIPELINE_RUN_ID="${OT_PIPELINE_RUN_ID:-test-${FRESH_NAME}-$$}"
    rm -rf "$root"
    trap test_shards_teardown EXIT
    for ((i = 1; i <= k; i++)); do
        mkdir -p "$root/s${i}"
        echo -e "${BLUE}shard ${i}/${k}: '${FRESH_NAME}-s${i}' on GPU ${card_list[i - 1]/:/ (}) slot, ports +${offsets[i]}: $(test_shard_plan "$k" "$i")${NC}" >&2
        test_shard_run "$k" "$i" "${card_list[i - 1]}" "${offsets[i]}" "$root/s${i}" >"$root/s${i}/shard.log" 2>&1 &
        shard_of[$!]="$i"
    done
    # Every shard runs to its end (bash `wait -n -p`); a failing one is reported, never stopped.
    while ((${#shard_of[@]})); do
        done_pid=""
        wait -n -p done_pid "${!shard_of[@]}" || true
        [[ -n "$done_pid" && -n "${shard_of[$done_pid]:-}" ]] || continue
        # A shard that ended (any way) no longer holds the others at a barrier.
        mkdir -p "$root/barriers" && : >"$root/barriers/exit.s${shard_of[$done_pid]}"
        echo -e "${BLUE}shard ${shard_of[$done_pid]} finished (log: ${root}/s${shard_of[$done_pid]}/shard.log)${NC}" >&2
        unset "shard_of[$done_pid]"
    done
    test_shards_verdict "$k" "$root"
}

# test_shards_teardown: every shard stack goes, as the single stack does (RELEASE_TEST_KEEP=1 keeps).
test_shards_teardown() {
    local i
    if [[ "${RELEASE_TEST_KEEP:-0}" == "1" ]]; then
        echo "RELEASE_TEST_KEEP=1: leaving the shard deployments '${FRESH_NAME}-s*' up" >&2
        return
    fi
    for ((i = 1; i <= 4; i++)); do
        fresh_stack_teardown "${FRESH_NAME}-s${i}"
    done
}

# test_shards_verdict <k> <root>: the stage's criteria from the shards' files, then exit.
test_shards_verdict() {
    local k="$1" root="$2" i down="" step src rc=0 st fails="" nm="" images_fail="" images_nm="" auth_rc=0 wizard_rc=0
    for ((i = 1; i <= k; i++)); do
        [[ -s "$root/s${i}/up" ]] && down+="$(cat "$root/s${i}/up"); "
    done
    [[ -z "$down" ]] || fail_precondition "${down}" "read ${root}/s*/shard.log, fix the cause, re-run the test stage"
    record dev-stack-up pass "${k} isolated fresh stacks"
    for ((i = 1; i <= k; i++)); do
        IFS=$'\t' read -r st src <"$root/s${i}/images" || st=not-measured src="shard ${i}: no image record"
        case "$st" in
            pass) ;;
            fail) images_fail+="${src}; " ;;
            *) images_nm+="${src}; " ;;
        esac
        while read -r step st; do
            [[ "$st" =~ ^[0-9]+$ ]] || continue
            case "$step" in
                wizard) wizard_rc="$st" ;;
                auth | auth-images) ((st == 0)) || auth_rc="$st" ;;
                *)
                    ((st == 5)) && st=4
                    if ((st == 4)); then
                        nm+="shard ${i} ${step}; "
                    elif ((st != 0)); then
                        fails+="shard ${i} ${step}: $(rc_reason "$step" "$st"); "
                    fi
                    ;;
            esac
        done <"$root/s${i}/steps"
    done
    cp "$root/s1/tested-images.tsv" "$TESTED_FILE" 2>/dev/null || true
    if [[ -n "$images_fail" ]]; then
        record tested-images-recorded fail "${images_fail}" "./scripts/release/release.sh build ${VERSION}, then re-run test"
        rc=1
    elif [[ -n "$images_nm" ]]; then
        record tested-images-recorded not-measured "${images_nm}" "python3 scripts/test/stack-images.py show --project otfresh-${FRESH_NAME}-s1"
        rc=1
    else
        record tested-images-recorded pass "every shard runs the ${HOST_ARCH} legs of legs.tsv; per shard in ${root}/s*/tested-images.tsv"
    fi
    if ((wizard_rc == 0)); then
        record first-run-wizard-e2e pass
    else
        record first-run-wizard-e2e fail "$(rc_reason run-e2e-first-run.sh "$wizard_rc")" "read ${root}/s1/shard.log"
        rc=1
    fi
    # The exactly-once proof and the phase-1 skip ceiling only count when every step reached a verdict.
    if [[ -z "$fails" ]]; then
        why="$(test_shards_coverage "$root" integration.manifest)" || fails+="live lane coverage: ${why}; "
        why="$(test_shards_coverage "$root" e2e-phase1.manifest)" || fails+="e2e phase 1 coverage: ${why}; "
        [[ -n "$fails" ]] || why="$(test_shards_e2e_skips "$root")" || nm+="${why}; "
    fi
    if [[ -n "$fails" ]]; then
        record integration-gate fail "${fails}" "read ${root}/s*/shard.log; each shard's artifacts are under ${root}/s*/artifacts"
        rc=1
    elif [[ -n "$nm" ]]; then
        record integration-gate not-measured "NOT MEASURED: ${nm}" "read the ⊘ phases in ${root}/s*/shard.log"
        rc=1
    else
        record integration-gate pass "${k} shards, each split phase proven exactly-once. ${FRONTEND_NOTE}"
    fi
    if ((auth_rc == 0)); then
        record auth-e2e pass
    else
        record auth-e2e fail "$(rc_reason run-auth-e2e.sh "$auth_rc")" "read ${root}/s${k}/shard.log"
        rc=1
    fi
    criteria_assert_all_checked
    if [[ "$JSON_OUT" == "true" ]]; then
        printf '{"stage":"test","version":"%s","status":"%s","criteria":[%s],"next":%s}\n' \
            "$VERSION" "$([[ $rc -eq 0 ]] && echo pass || echo fail)" "$(criteria_json)" \
            "$([[ $rc -eq 0 ]] && echo '["scan"]' || echo '["fix the failing suites"]')"
    fi
    exit "$rc"
}
