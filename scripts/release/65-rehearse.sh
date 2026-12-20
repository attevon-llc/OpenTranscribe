#!/bin/bash
# shellcheck disable=SC2329 # the cleanup function is installed with `trap` and ShellCheck 0.12 reports a trap handler as never invoked when the script also calls `exit` (inventory/shell.md F6); the interrupt handler is called only from it
# The six release scenarios: D the model downloader from a cold cache, then A fresh
# install, B upgrade from the previous release, C the lite (CPU-only, cloud-ASR)
# deployment, O the offline package with no network, and H the Helm chart on throwaway k3d clusters (CPU, then GPU). D runs first
# because A seeds its model cache from D's output.
#
# This is the stage that proves the release, and the only one that needs the live
# stack STOPPED — the stock chain (B from the newest source, then A standard) runs under the
# installer's stock container names and ports 5173-5180 by design, so it exercises what a real
# user gets. A tiny, A small, the older B hops and C each run in their own namespace and port
# block (scripts/release-tests/lib/scenario-names.sh), so a scheduler can run them beside it:
# `--scenario <id>` runs one (ids and order: rehearse-scenarios.sh) and `--verdict-only` records
# every criterion from what they left. With neither, every scenario runs here in order.
#
# Taking someone's deployment down stays a HUMAN call — but it is no longer a manual
# two-step. Given approval it stops the stack, rehearses, and restarts it to the state it
# found. Approval is `--yes`, `RELEASE_AUTO_STOP_STACK=true`, or an interactive prompt;
# with none of those and no tty it still refuses and prints the command, so an unattended
# caller can never silently stop a stack. The restart runs from an EXIT/INT/TERM trap, so
# a failed scenario or a Ctrl-C still puts the host back rather than leaving it down.
#
# Scenario C exists because `docker-build-push.sh all` BUILDS the lite image and a
# release would PUBLISH it, while nothing under scripts/release/ ever ran it — so
# lite shipped with zero release-time functional evidence (issue #667). That matters
# more than it sounds: the full/CUDA image publishes no arm64 manifest, so
# arm64_deployment_preflight() defaults every arm64 host to DEPLOYMENT_MODE=lite.
# Lite is the ONLY deployment those users can install, and it was the one shape the
# rehearsal never exercised.
#
# It publishes nothing: test-lite-mode.sh runs the build stage's lite legs (a missing tag is built
# by scripts/build/docker-build-push.sh, BUILD_MODE=local) and pins pull_policy: never, so it
# needs no Docker Hub artifact and creates none.
#
# Scenario D (test-cold-model-download.sh) needs no stopped stack and binds nothing; it is
# here because a fresh install is the moment a real user runs the downloader, and every
# other scenario skips it (unattended install + seeded cache). See that script's header.
#
# Exit: 0 all scenarios passed · 1 a scenario failed · 3 live stack still running ·
#       4 operator declined a scenario's confirmation prompt (nothing ran —
#       scripts/release/release.sh records this as ledger status=aborted, never
#       =failed, and --force-rehearse does not apply to it: re-run and answer
#       the prompt, or pass --yes)

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT" || exit 2

# `--cold-cache-only` runs Scenario D alone (R7): release.sh starts it right after `build`,
# beside `scan`, and a later full `rehearse` reuses the evidence when it is still valid. It
# stops no stack, records no criteria and exits 0 only when D's own run exited 0.
COLD_ONLY=false
# `--scenario <id>` runs ONE scenario (rehearse-scenarios.sh lists the ids) and records no criteria:
# the pipeline schedules them in parallel (plan 7.3). `--verdict-only` records every criterion from
# what those runs left in the state directory and runs nothing. Neither stops or starts the live
# stack: a stock scenario refuses (3) while the stock names or ports are taken.
SCENARIO_ID=""
VERDICT_ONLY=false
case "${1:-}" in
    --cold-cache-only)
        COLD_ONLY=true; shift
        ;;
    --scenario)
        SCENARIO_ID="${2:?--scenario needs an id}"; shift 2
        ;;
    --verdict-only)
        VERDICT_ONLY=true; shift
        ;;
esac
MODE=full
[[ -z "$SCENARIO_ID" ]] || MODE=scenario
[[ "$VERDICT_ONLY" != "true" ]] || MODE=verdict

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"
# Set by release.sh's patch_prepare() (scripts/release/patch-lib.sh) when
# --patch resolved a waivable patch delta. Empty on every other invocation, so
# the normal path below is completely unaffected.
PATCH_SKIP_REASON="${OT_PATCH_SKIP_REASON:-}"
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Severities come from release-criteria.yaml; the pass/fail outcome comes from here. See
# criteria-lib.sh — the contract is bidirectional, so an id recorded but not declared, or
# declared but not recorded, is exit 2 (misuse of the pipeline's own wiring, never a
# statement about the release). The 0/1/3/4 verdict contract below is unchanged.
# Exported: the consumer of this variable now lives in criteria-lib.sh, across a file
# boundary, so a bare assignment would be invisible to both shellcheck and a reader.
export STAGE_ID=rehearse
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"
# shellcheck source=scripts/release/live-stack-lib.sh
source "$SCRIPT_DIR/live-stack-lib.sh"
# shellcheck source=scripts/release/rehearse-local-source.sh
source "$SCRIPT_DIR/rehearse-local-source.sh"
# shellcheck source=scripts/release/rehearse-scenarios.sh
source "$SCRIPT_DIR/rehearse-scenarios.sh"

# Filter by compose project label, not a name prefix -- see 10-preflight.sh's
# live-stack check for why a naive prefix match false-positives on unrelated
# containers (e.g. "opentranscribe-homepage").
#
# ⚠️ BOTH project labels, not just one (issue #783) -- reusing the SAME
# ${OPENTR_STOP_PROJECT_LABEL:-opentranscribe} / ${OPENTR_STOP_PROJECT_LABEL_ALT:-transcribe-app}
# mechanism 10-preflight.sh's live-stack check already uses, not a second definition of
# "what are the two legitimate project names" to drift out of sync. A repo clone's
# compose project defaults to the DIRECTORY name, so `./opentr.sh start dev` from this
# checkout runs under `transcribe-app` while a curl/one-liner install runs under
# `opentranscribe`. Checking only the latter recorded `live-stack-stopped` PASS with the
# dev stack fully up (measured 2026-09-06: 0 matches for `opentranscribe`, 20 for
# `transcribe-app`), and this stage then died several minutes later in
# gr_check_ports_free with a message about ports instead of the real cause.
#
# Captured rather than piped into `grep -q`: under `set -o pipefail`, grep -q closes the
# pipe on its first match and `docker ps` can die with SIGPIPE, turning "the stack IS up"
# into a reported all-clear.
live_stack_names="$(lsl_live_stack_names)"
# Set when THIS run stopped the stack, so the trap below puts it back exactly as found.
# Never set when the stack was already down: restoring a stack the operator had
# deliberately stopped is its own surprise.
STACK_STOPPED_BY_US=false

#: Tear down whatever scenario stack was mid-flight. Only reached on an INTERRUPTED run —
#: each scenario cleans up after itself on its own normal and failing paths.
#:
#: Without this, a Ctrl-C (or any TERM) leaves the scenario's containers AND its stock-named
#: volumes behind, and the next rehearsal does not merely inherit clutter -- it FAILS, twice
#: over. The containers hold ports 5173-5180, so it dies in gr_check_ports_free with a port
#: message rather than the real cause; and `opentranscribe_*_data` volumes make the guardrail
#: refuse outright, correctly, because "a fresh-install test against these is NOT a fresh
#: install: the database still holds the previous run's credentials". Observed 2026-09-13:
#: one interrupted run cost the NEXT run its entire fresh-install scenario.
#:
#: Scoped BY LABEL, never by name grep -- a bare name grep destroyed an unrelated container
#: on this host once (issue #693). `docker stop`, never kill: same reason the stack stop uses
#: opentr.sh.
#:
#: Volumes go through reap-abandoned-stacks.sh, not a raw `docker volume rm`: it removes only a
#: project whose ownership record (lib/stack-ownership.sh, written before the scenario's first
#: `up`) names a run that is no longer alive, and re-checks each volume for the
#: `.opentranscribe-live-data` marker. Leaving them, as this handler used to, made the next
#: rehearsal refuse every scenario (2026-12-10, after a logout killed run 5's predecessor).
#: Signals are ignored while it runs: that logout's second signal cut this handler off after
#: `docker stop` and before `docker rm`.
teardown_scenario_stack_on_interrupt() {
    ./scripts/release-tests/reap-abandoned-stacks.sh >&2 || true
    local stragglers
    stragglers="$(docker ps -q --filter "label=com.opentranscribe.release-test" 2>/dev/null || true)"
    [[ -n "$stragglers" ]] || return 0

    echo -e "${YELLOW}Interrupted mid-scenario — stopping its containers so the next run is not blocked${NC}" >&2
    # xargs rather than an unquoted expansion: the id lists are newline-separated, and
    # splatting a command substitution is fragile (SC2046). `-r` makes an empty list a
    # no-op instead of invoking docker with no arguments.
    printf '%s\n' "$stragglers" | xargs -r docker stop >/dev/null 2>&1 || true
    docker ps -aq --filter "label=com.opentranscribe.release-test" 2>/dev/null |
        xargs -r docker rm >/dev/null 2>&1 || true

    local leftover_vols
    leftover_vols="$(docker volume ls -q --filter "name=^opentranscribe_" 2>/dev/null || true)"
    if [[ -n "$leftover_vols" ]]; then
        echo -e "${YELLOW}Unrecorded scenario volumes remain; the next fresh-install run will refuse until they go:${NC}" >&2
        echo "$leftover_vols" | sed 's/^/           /' >&2
        echo -e "${YELLOW}  re-run with OT_RELEASE_TEST_RESET_VOLUMES=1 (it re-checks each for the live-data marker)${NC}" >&2
    fi
}

# D's cache is several GB, written as uid 1000. Removed (evidence kept) once Scenario A has
# seeded from it, and from the EXIT trap on every other path.
purge_cold_cache() {
    [[ -n "$COLD_CACHE_ROOT" && -d "$COLD_CACHE_ROOT/cache" ]] || return 0
    TEST_ROOT="$COLD_CACHE_ROOT" ./scripts/release-tests/test-cold-model-download.sh --purge-cache --yes >/dev/null 2>&1 ||
        echo -e "${YELLOW}could not remove $COLD_CACHE_ROOT/cache — remove it by hand${NC}" >&2
}

restore_live_stack() {
    stop_scenario_h # an interrupt (INT/TERM/HUP exit through here) must not leave H's cluster up
    rls_stop        # the local file server, when RELEASE_REHEARSE_SOURCE=local started one
    purge_cold_cache
    # Runs before the dev-stack restart on purpose: the scenario stack binds the SAME stock
    # ports the dev stack wants, so starting dev first would race it.
    trap '' INT TERM HUP
    teardown_scenario_stack_on_interrupt
    trap - INT TERM HUP

    # Deferred restores (RELEASE_DEFER_STACK_RESTORE=1) leave the stack down for `smoke`; see
    # live-stack-lib.sh. A stack the operator stopped by hand is never started here.
    local stopped_by_us="$STACK_STOPPED_BY_US"
    STACK_STOPPED_BY_US=false # idempotent: EXIT fires after an explicit call
    lsl_restore_after_stage "$VERSION" "$stopped_by_us"
}
# --- BEGIN scenario-h-background ---
# Scenario H (RH-2) runs BESIDE A, B and C: it binds no stock port (k3d `--no-lb`, `kubectl
# port-forward` to an ephemeral port) and creates its own uniquely named cluster
# (deploy/helm/tests/lib/cluster.sh), so nothing makes it wait for them. CPU then GPU, never two
# clusters at once, as one background job. Job control is on for the launch only, so the job leads
# its own process group: an interrupt stops the whole of it (the installers, k3d, helm) with one
# SIGTERM, and the terminal's SIGINT does not reach it unasked (the pattern of test-matrix.sh's
# background legs). Its output goes to a log replayed in one block when it is collected.
H_PID=""
H_LOG=""
H_RC_FILE=""
helm_aliases=""

# The job itself: each install's rc goes to H_RC_FILE, the only way out of a background subshell.
scenario_h_run() {
    local cpu_rc=0 gpu_rc=0
    echo -e "${BLUE}Scenario H — Helm chart, CPU install${NC}" >&2
    rehearse_timed "Scenario H (cpu)" deploy/helm/tests/install-cpu.sh --yes "${helm_images[@]}" || cpu_rc=$?
    if [[ -n "${OT_HELM_GPU_UUID:-}" ]]; then
        echo -e "${BLUE}Scenario H — Helm chart, GPU install on ${OT_HELM_GPU_UUID}${NC}" >&2
        rehearse_timed "Scenario H (gpu)" deploy/helm/tests/install-gpu.sh --yes "${helm_images[@]}" || gpu_rc=$?
    else
        echo -e "${YELLOW}Scenario H: OT_HELM_GPU_UUID is not set; the GPU install did not run${NC}" >&2
        gpu_rc=3
    fi
    printf '%s %s\n' "$cpu_rc" "$gpu_rc" >"$H_RC_FILE"
}

# Resolve the release's own host legs (aliases created here stay until the end: they ARE the built
# legs, the same images A, B and C run). 1 when there are none: H did not run (rc 3).
resolve_helm_images() {
    helm_aliases="$(mktemp -t ot-helm-aliases.XXXXXX)"
    # shellcheck source=deploy/helm/tests/lib/release-images.sh
    source "$REPO_ROOT/deploy/helm/tests/lib/release-images.sh"
    mapfile -t helm_images < <(hr_chart_images "$REPO_ROOT/.release/${VERSION}/legs.tsv" "$VERSION" "$helm_aliases") &&
        ((${#helm_images[@]} == 3))
}

# `--scenario H`: the same job in the foreground. Returns the worse of the two installs' rcs.
run_scenario_h_foreground() {
    local cpu gpu
    H_RC_FILE="$RH_STATE_DIR/H.verdicts"
    rm -f "$H_RC_FILE"
    if resolve_helm_images; then
        scenario_h_run || true
        hr_remove_aliases "$helm_aliases"
    else
        printf '3 3\n' >"$H_RC_FILE"
    fi
    read -r cpu gpu <"$H_RC_FILE" 2>/dev/null || {
        cpu=1
        gpu=1
    }
    return $((cpu > gpu ? cpu : gpu))
}

# Start the job in the background; its verdicts land in the state directory (rehearse-scenarios.sh).
start_scenario_h() {
    if ! resolve_helm_images; then
        printf '3 3\n' >"$RH_STATE_DIR/H.verdicts"
        rh_write_rc H 3
        return 0
    fi
    H_LOG="$(mktemp -t ot-scenario-h.XXXXXX)"
    H_RC_FILE="$RH_STATE_DIR/H.verdicts"
    rm -f "$H_RC_FILE"
    set -m
    scenario_h_run >"$H_LOG" 2>&1 &
    H_PID=$!
    set +m
    echo -e "${BLUE}Scenario H started in the background (process group ${H_PID}); its log follows Scenario C${NC}" >&2
}

# Collect the job: GNU Bash `wait <pid>` returns once that child has ended. The verdicts come from
# H_RC_FILE; a job that wrote none (it died) is a failure of both installs, never a pass.
finish_scenario_h() {
    [[ -n "$H_PID" ]] || return 0
    wait "$H_PID" || true
    H_PID=""
    cat "$H_LOG" >&2
    if ! read -r helm_cpu_rc helm_gpu_rc <"$H_RC_FILE" || [[ -z "$helm_cpu_rc" || -z "$helm_gpu_rc" ]]; then
        echo -e "${RED}Scenario H ended without recording its verdicts${NC}" >&2
        helm_cpu_rc=1
        helm_gpu_rc=1
        printf '1 1\n' >"$H_RC_FILE"
    fi
    rm -f "$H_LOG"
    rh_write_rc H "$((helm_cpu_rc > helm_gpu_rc ? helm_cpu_rc : helm_gpu_rc))"
    hr_remove_aliases "$helm_aliases"
}

# SIGTERM to the job's process group (only what this stage started), then wait for it: never
# SIGKILL, so cluster.sh's own trap can delete the cluster. Its log is still printed.
stop_scenario_h() {
    if [[ -n "$H_PID" ]]; then
        echo -e "${YELLOW}stopping Scenario H's process group ${H_PID} with SIGTERM and waiting for it${NC}" >&2
        kill -TERM -- "-$H_PID" 2>/dev/null || true
        wait "$H_PID" 2>/dev/null || true
        H_PID=""
        cat "$H_LOG" >&2 || true
        rm -f "$H_LOG"
    fi
    if [[ -n "$helm_aliases" ]] && declare -F hr_remove_aliases >/dev/null; then
        hr_remove_aliases "$helm_aliases"
    fi
    return 0
}
# --- END scenario-h-background ---

# On EXIT so an aborted or failed scenario still puts the host back. INT/TERM too: a
# Ctrl-C mid-rehearsal used to leave the operator's stack down with no hint why.
# INT/TERM must END the run: a handler that returns hands control back to the interrupted
# rehearsal, which would carry on against the stack just torn down. EXIT does the restoring.
trap restore_live_stack EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# A logout is SIGHUP first: it must end the run through the same EXIT path.
trap 'exit 129' HUP
# One scenario, or the verdict alone, touches neither the live stack nor D's cache on the way out:
# a scheduled scenario's stack is torn down by the scenario itself (OT_RELEASE_TEST_TEARDOWN_ON_EXIT),
# and the cache goes in the verdict, after every Scenario A copied it.
if [[ "$MODE" != full ]]; then
    trap 'stop_scenario_h; rls_stop' EXIT
fi
# Every scenario tears down the compose project it owns on every exit, pass, fail or signal
# (lib/stack-ownership.sh); run standalone, a scenario leaves its stack up for inspection.
export OT_RELEASE_TEST_TEARDOWN_ON_EXIT=1
OT_REHEARSAL_RUN_ID="rehearse-${VERSION:-unknown}-$(date -u +%Y%m%dT%H%M%SZ)-$$"
export OT_REHEARSAL_RUN_ID

# Scenario D (cold-cache model download). Its criteria are read from the evidence it writes
# under COLD_CACHE_ROOT, via the same oracle the scenario uses, so this stage and the
# scenario's own REPORT.md cannot disagree. An unset COLD_CACHE_ROOT (a --patch waiver) leaves
# every D criterion not-measured, never a pass. A caller-supplied root is honoured but must be
# EMPTY: the scenario refuses a reused root, because a warm cache is not a cold one.
cold_rc=0
COLD_CACHE_ROOT="${COLD_CACHE_ROOT:-}"
COLD_CACHE_ORACLE="$REPO_ROOT/scripts/release-tests/lib/cold-model-download.py"

COLD_STATE_DIR="$REPO_ROOT/.release/${VERSION:-unknown}"
COLD_ROOT_FILE="$COLD_STATE_DIR/cold-cache-root"
COLD_IMAGE_FILE="$COLD_STATE_DIR/cold-cache-image-id"
BACKEND_IMAGE="${DOCKERHUB_USERNAME:-davidamacey}/opentranscribe-backend:${VERSION}"

# The image ID Scenario D ran (or would run) against. Empty when docker cannot say, and an
# empty ID is never a match: reuse requires positive proof it is the same bytes.
backend_image_id() { docker image inspect --format '{{.Id}}' "$BACKEND_IMAGE" 2>/dev/null || true; }

# --- BEGIN cold-cache-scenario ---
# Runs Scenario D into COLD_CACHE_ROOT and seeds A only from a cache that passed EVERY D
# criterion: a run whose downloads exited 0 but left weights missing, or whose nltk tree is
# suspect, would hand A the gap. Sets cold_rc and, on all-pass, OT_COLD_CACHE_SEED.
scenario_d_run() {
    echo -e "${BLUE}Scenario D — cold-cache model download (CPU, empty cache, the image under test)${NC}" >&2
    # shellcheck source=scripts/release-tests/lib/test-runs-dir.sh
    source "$SCRIPT_DIR/../release-tests/lib/test-runs-dir.sh"
    COLD_CACHE_ROOT="${COLD_CACHE_ROOT:-$OT_TEST_RUNS_DIR/ot-reltest-coldcache-$(date +%Y%m%d-%H%M%S)}"
    TEST_ROOT="$COLD_CACHE_ROOT" ./scripts/release-tests/test-cold-model-download.sh --yes || cold_rc=$?
    local cold_all_pass=true cold_criterion cold_seen
    for cold_criterion in download weights; do
        cold_seen="$(python3 "$COLD_CACHE_ORACLE" outcome --root "$COLD_CACHE_ROOT" --criterion "$cold_criterion" || true)"
        [[ "${cold_seen%%$'\t'*}" == "pass" ]] || cold_all_pass=false
    done
    if [[ "$cold_all_pass" == "true" ]]; then
        export OT_COLD_CACHE_SEED="$COLD_CACHE_ROOT/cache"
        echo -e "${GREEN}Scenario A will seed its model cache from Scenario D's cold download${NC}" >&2
    fi
}
# --- END cold-cache-scenario ---

# Scenario D run on its own (`--cold-cache-only`, `--scenario D`): its root and the image ID it ran
# against go under .release/<v>/ for a later run to reuse (cold_evidence_reusable). Returns cold_rc.
run_and_record_scenario_d() {
    local image_before
    mkdir -p "$COLD_STATE_DIR"
    rm -f "$COLD_ROOT_FILE" "$COLD_IMAGE_FILE" # never leave a stale pair beside a new run
    image_before="$(backend_image_id)"
    scenario_d_run
    if [[ $cold_rc -eq 0 && -n "$image_before" ]]; then
        printf '%s\n' "$COLD_CACHE_ROOT" >"$COLD_ROOT_FILE"
        printf '%s\n' "$image_before" >"$COLD_IMAGE_FILE"
    fi
    return "$cold_rc"
}

# R7: a `--cold-cache-only` run (release.sh starts it right after `build`) left its root and the
# image ID it ran against under .release/<v>/. The full rehearse reuses that evidence ONLY when
# (1) the recorded image ID equals the current image's, and (2) the oracle passes all three
# criteria. Otherwise it runs D itself, exactly as before. The criteria are still recorded by
# this stage, from the same oracle, so nothing is waived.
cold_evidence_reusable() {
    [[ -z "${COLD_CACHE_ROOT:-}" && -f "$COLD_ROOT_FILE" && -f "$COLD_IMAGE_FILE" ]] || return 1
    local root recorded current criterion seen
    root="$(<"$COLD_ROOT_FILE")"
    recorded="$(<"$COLD_IMAGE_FILE")"
    current="$(backend_image_id)"
    [[ -n "$recorded" && "$recorded" == "$current" && -d "$root" ]] || return 1
    for criterion in download weights; do
        seen="$(python3 "$COLD_CACHE_ORACLE" outcome --root "$root" --criterion "$criterion" || true)"
        [[ "${seen%%$'\t'*}" == "pass" ]] || return 1
    done
    COLD_CACHE_ROOT="$root"
    return 0
}

# --- BEGIN stage-residue-preflight ---
# RH-1: ask once, before Scenario D, what every scenario's preflight would refuse (unrecorded stock
# volumes, containers on the stock names, other listeners on 5173-5180). Rehearsal run 5 learned it
# in Scenario A, after D had spent 448 s, and every scenario after A failed on the same residue. The
# live stack's own containers and ports are not residue: this stage stops that stack before A.
# Asked for the stock project and then for every namespace this run uses (plan 7.2): a namespace's
# leftover project, `<ns>-*` names or listeners on its port block refuse its scenario just the same.
stage_residue_clean() {
    local status=0 id ns
    OT_REHEARSE_LIVE_NAMES="$live_stack_names" ./scripts/release-tests/rehearse-preflight.sh || status=1
    while IFS= read -r id; do
        ns="$(rh_scenario_ns "$id")"
        [[ -n "$ns" ]] || continue
        (
            rh_enter_namespace "$id" >/dev/null || exit 1
            GR_STAGE_PORTS="$(sc_ports | tr '\n' ' ')" OT_REHEARSE_LIVE_NAMES="" \
                ./scripts/release-tests/rehearse-preflight.sh
        ) || status=1
    done < <(rh_scenario_ids)
    return "$status"
}
# --- END stage-residue-preflight ---

if [[ "$COLD_ONLY" == "true" ]]; then
    # No stack is touched, so none of the EXIT/INT machinery above may fire: its purge would
    # delete the cache this run exists to leave behind.
    trap - EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    if [[ -n "$PATCH_SKIP_REASON" ]]; then
        echo -e "${YELLOW}--patch: Scenario D waived; nothing to run early${NC}" >&2
        exit 0
    fi
    if ! stage_residue_clean; then
        echo -e "${RED}Scenario D not started: every scenario would refuse this host (above).${NC}" >&2
        exit 3
    fi
    run_and_record_scenario_d
    exit $cold_rc
fi

if [[ "$MODE" == full && -n "$live_stack_names" ]]; then
    # Automating the stop/restart dance, but NOT the decision. Taking someone's deployment
    # down stays a human call -- it is just no longer a manual two-step. Approval comes from
    # `--yes` (the pipeline's existing "I mean it" signal), an explicit
    # RELEASE_AUTO_STOP_STACK=true, or an interactive prompt. With none of those and no tty,
    # the original refusal stands, so an unattended caller can never silently stop a stack.
    # (the decision itself lives in live-stack-lib.sh, shared with 85-smoke.sh)
    auto_stop=false
    lsl_approved_to_stop "$live_stack_names" "the scenarios" && auto_stop=true

    if [[ "$auto_stop" != "true" ]]; then
        record live-stack-stopped fail "the live stack is running" "./opentr.sh stop"
        echo -e "${RED}The live stack is running; the scenarios cannot run beside it.${NC}" >&2
        echo -e "${YELLOW}  ./opentr.sh stop     # preserves all data${NC}" >&2
        echo -e "${YELLOW}  (restart afterwards with ./opentr.sh start dev)${NC}" >&2
        echo -e "${YELLOW}  or re-run with --yes / RELEASE_AUTO_STOP_STACK=true to do both automatically${NC}" >&2
        # Exit 3 (precondition unmet) as before. Deliberately BEFORE
        # criteria_assert_all_checked: nothing ran, so the scenario criteria are genuinely
        # unchecked, and reporting that as wiring drift would bury the real reason.
        exit 3
    fi
fi

if [[ "$MODE" == full && -z "$PATCH_SKIP_REASON" ]] && ! stage_residue_clean; then
    record live-stack-stopped fail "this host holds release-test residue every scenario refuses" \
        "run the cleanup commands printed above, then re-run rehearse"
    echo -e "${RED}No scenario started: every one would refuse this host (above).${NC}" >&2
    exit 3
fi

# Scenario D runs HERE: after the stop was approved, before anything is stopped. It binds no
# port and uses no stock container name, so its minutes are not downtime for the live
# stack. Scenario A, later, installs from what it produced. (--cold-cache-only ran it earlier.)
if [[ "$MODE" == full && -z "$PATCH_SKIP_REASON" ]]; then
    # This run's scenario records start empty (a scheduler passes its own OT_REHEARSE_STATE_DIR).
    rm -rf "$RH_STATE_DIR"
    mkdir -p "$RH_STATE_DIR"
    if cold_evidence_reusable; then
        echo -e "${GREEN}Scenario D: reusing the cold-cache run from ${COLD_CACHE_ROOT} (same image, every criterion passed)${NC}" >&2
        export OT_COLD_CACHE_SEED="$COLD_CACHE_ROOT/cache"
    else
        scenario_d_run
    fi
    rh_write_rc D "$cold_rc"
fi

if [[ "$MODE" == full && -n "$live_stack_names" ]]; then
    # ./opentr.sh stop, never docker kill/pkill: see live-stack-lib.sh.
    if ! lsl_stop_stack; then
        record live-stack-stopped fail "$LSL_FAIL_REASON" "$LSL_FAIL_FIX"
        echo -e "${RED}${LSL_FAIL_REASON}; not proceeding (${LSL_FAIL_FIX}).${NC}" >&2
        exit 3
    fi
    STACK_STOPPED_BY_US=true
fi

# The label check above only knows the two stock compose projects. An `otfresh-*` fresh stack
# (what the `test` stage runs on) holds the same ports under neither label, and used to pass
# straight through to gr_check_ports_free's exit 1 — a scenario FAIL, not an unmet precondition.
# Ask who actually owns the ports. Runs AFTER the auto-stop above so that path is unaffected.
# --- BEGIN stock-port-owners-check ---
# shellcheck source=scripts/lib/stock-port-owners.sh
source "$REPO_ROOT/scripts/lib/stock-port-owners.sh"
stock_port_state=0
[[ "$MODE" != full ]] || stock_port_check || stock_port_state=$?
if [[ "$stock_port_state" -eq 1 ]]; then
    record live-stack-stopped fail "$STOCK_PORT_SUMMARY" "$STOCK_PORT_FIX"
    echo -e "${RED}${STOCK_PORT_SUMMARY}${NC}" >&2
    echo -e "${YELLOW}  stop it with: ${STOCK_PORT_FIX}${NC}" >&2
    echo -e "${YELLOW}  (the scenarios bind 5173-5180 under the installer's stock names)${NC}" >&2
    exit 3
fi
# --- END stock-port-owners-check ---
if [[ "$MODE" == verdict ]]; then
    # Scheduled scenario by scenario: each stock scenario wrote whether it found the field clear.
    field_line="$(rh_field_outcome)"
    record live-stack-stopped "${field_line%%$'\t'*}" "${field_line#*$'\t'}" "./opentr.sh stop, then re-run the stock chain"
elif [[ "$MODE" == full ]]; then
    record live-stack-stopped pass
fi

fresh_rc=0
upgrade_rc=0
lite_rc=0
# Scenario O, the offline package installed with no network.
offline_rc=0
# Scenario A once per footprint (plan 05, FP-5). `standard` is the run above, with no footprint named;
# tiny and small are two more runs of the same scenario. Each writes one record to this file.
fp_tiny_rc=0
fp_small_rc=0
fp_teardown_rc=0
FOOTPRINT_RECORDS="$REPO_ROOT/.release/${VERSION}/footprints.tsv"
# shellcheck source=scripts/release-tests/lib/footprint-row.sh
source "$REPO_ROOT/scripts/release-tests/lib/footprint-row.sh"
# The sources Scenario B upgrades from, and the file its phase 17b writes one verdict line per variant
# and source to (scripts/release-tests/lib/upgrade-variants.sh). Both stay empty when nothing ran.
upgrade_sources=()
UPGRADE_VARIANT_VERDICT_FILE=""
# Scenario C's teardown status. Separate from lite_rc on purpose — whether the lite
# deployment works is a fact about the RELEASE; whether this host then released its ports
# is a fact about the HOST. It still reaches the exit-code aggregation below, because
# teardown_scenario returns 3 (precondition) when the containers will not go away, and a
# stack that outlives the run blocks the NEXT rehearsal exactly as an unmet precondition
# does. Initialised here, not in the branch, so a --patch waiver (which runs no scenarios
# at all) still has it defined under `set -u`.
lite_teardown_rc=0
# Scenario H's two installs (deploy/helm/tests). 0 here, like the others, so a --patch waiver has them.
helm_cpu_rc=0
helm_gpu_rc=0

# Names still held by a previous scenario's stack, as a single string ("" = none).
#
# Deliberately NOT `docker ps ... | grep -q .`: this script runs under `set -o pipefail`,
# and `grep -q` closes the pipe on its first match, so `docker ps` can die with SIGPIPE and
# turn a stack that IS still up into a reported "all clear". Capturing the output has no
# such failure mode.
# $1 = the compose project the scenario ran under: `opentranscribe` for the stock chain, the
# namespace for the others. Asking about the stock project after C proved nothing about C's
# containers (STK plan R4).
# Prints the UTC start and duration_s of whatever it runs (LOOP_SPEED_PLAN M1: the rehearsal had
# no per-scenario times, so its ~27 min was reconstructed from file mtimes). Returns the command's rc.
rehearse_timed() {
    local label="$1" t0=$SECONDS rc=0; shift
    echo -e "${BLUE}${label} started $(date -u +%FT%TZ)${NC}" >&2
    "$@" || rc=$?
    echo -e "${BLUE}${label} done duration_s=$((SECONDS - t0)) rc=${rc}${NC}" >&2
    return "$rc"
}

# --- BEGIN remote-matches-local ---
# The installer downloads the branch from origin, so a branch that exists there but lags the local
# commit installs OLD deployment files while the ledger records the rehearsal against HEAD.
# Measured on v0.7.0: origin still held the pre-CVE-fix tip after six local fix commits, and the
# existence check alone would have passed. Returns 1 (and says why) unless they are one commit.
rehearse_remote_matches_local() {
    local branch="$1" remote local_sha
    remote="$(git -C "$REPO_ROOT" ls-remote --heads origin "$branch" | cut -f1)"
    local_sha="$(git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/heads/${branch}" || true)"
    [[ -n "$remote" && "$remote" == "$local_sha" ]] && return 0
    echo -e "${RED}✗ origin/${branch} is ${remote:-missing}, but the local branch is ${local_sha:-missing}.${NC}" >&2
    echo -e "${RED}  The scenarios install what origin holds, so push first: git push origin ${branch}${NC}" >&2
    return 1
}
# --- END remote-matches-local ---

stock_containers() {
    docker ps -a --filter "label=com.docker.compose.project=${1:?compose project}" --format '{{.Names}}'
}

# Every scenario ends with its stack UP, deliberately: run standalone, you want to poke at
# the thing you just installed. But the stock chain binds the stock container names and ports
# 5173-5180, and a namespace is reused by the next run of the same scenario, so the next
# scenario's guardrails refuse to start while the previous stack exists.
#
# So the ORCHESTRATOR tears each one down before the next. That is different from stopping
# the operator's live deployment, which this stage still refuses to do: these are containers
# this stage created moments ago.
#
# Returns 3 (precondition unmet) when the names do not release, so the caller can skip the
# next scenario rather than watch it fail for a reason that is not about the release.
teardown_scenario() {
    local label="$1" project="$2"; shift 2
    echo -e "${BLUE}Tearing down ${label}'s stack so the next scenario can bind its ports${NC}" >&2
    # Keep the scenario's REPORT.md, run.log and diagnostics/ (lib/stack-evidence.sh): the
    # criteria below tell the operator to read them.
    OT_RELEASE_TEST_KEEP_EVIDENCE=1 "$@" --cleanup --yes || {
        echo -e "${YELLOW}${label} cleanup reported a problem; continuing${NC}" >&2
    }

    # Cleanup is asynchronous at the docker level — a container in 'Removing' still holds its
    # port bindings, and the next preflight would see a stale name. Wait for the names to
    # actually disappear rather than racing them.
    local _
    for _ in $(seq 1 30); do
        [[ -z "$(stock_containers "$project")" ]] && break
        sleep 2
    done
    if [[ -n "$(stock_containers "$project")" ]]; then
        echo -e "${RED}${label}'s containers did not go away; the next scenario cannot start${NC}" >&2
        docker ps -a --filter "label=com.docker.compose.project=${project}" --format '  {{.Names}}\t{{.Status}}' >&2
        return 3
    fi
    return 0
}

# The file every Scenario A run appends its footprint row to (the serial run starts it empty).
prepare_footprints() {
    mkdir -p "$(dirname "$FOOTPRINT_RECORDS")"
    export FOOTPRINT_RECORDS_FILE="$FOOTPRINT_RECORDS"
}

# --- BEGIN one-scenario-mode ---
# `--scenario <id>`: one scenario, its rc in the state directory, no criteria. A stock one (B-stock,
# A-std) needs the stock names and ports free and never stops the live stack to get them.
if [[ "$MODE" == scenario ]]; then
    if [[ -n "$PATCH_SKIP_REASON" ]]; then
        echo -e "${YELLOW}--patch: Scenario ${SCENARIO_ID} waived — ${PATCH_SKIP_REASON}${NC}" >&2
        exit 0
    fi
    if rh_is_stock "$SCENARIO_ID"; then
        stock_port_state=0
        stock_port_check || stock_port_state=$?
        if [[ -n "$live_stack_names" || "$stock_port_state" -eq 1 ]]; then
            mkdir -p "$RH_STATE_DIR"
            printf 'fail\t%s\n' "${STOCK_PORT_SUMMARY:-the live stack is running}" >"$RH_STATE_DIR/$SCENARIO_ID.field"
            rh_write_rc "$SCENARIO_ID" 3
            echo -e "${RED}${SCENARIO_ID} runs on the stock names and ports, which are taken: ./opentr.sh stop first${NC}" >&2
            exit 3
        fi
    fi
    case "$SCENARIO_ID" in
        D | H | O) ;; # D, H and O download nothing from the branch under test
        *)
            rehearse_prepare_source
            prepare_footprints
            ;;
    esac
    scenario_status=0
    rh_run_scenario "$SCENARIO_ID" || scenario_status=$?
    exit "$scenario_status"
fi
# --- END one-scenario-mode ---

if [[ -n "$PATCH_SKIP_REASON" ]]; then
    # --patch waived the rehearsal (scripts/release/patch-lib.sh decided the
    # diff touches none of PATCH_REHEARSAL_TRIGGERS). fresh_rc/upgrade_rc/
    # lite_rc stay 0 from their init above, so the aggregation below is
    # completely unaffected — this is a WAIVER, not three scenarios that
    # happened to pass.
    echo -e "${YELLOW}--patch: rehearsal scenarios WAIVED — ${PATCH_SKIP_REASON}${NC}" >&2
elif [[ "$MODE" == full ]]; then
    # The serial path (`release.sh rehearse` alone): every scenario in rehearse-scenarios.sh's
    # order, the stock chain (B-stock, then A-std) first, one at a time, each torn down after itself.
    # H runs beside them (it binds no stock port).
    rehearse_prepare_source
    rm -f "$FOOTPRINT_RECORDS"
    prepare_footprints
    start_scenario_h
    while IFS= read -r scenario_id; do
        [[ "$scenario_id" == D || "$scenario_id" == H ]] && continue
        echo -e "${BLUE}Scenario ${scenario_id}${NC}" >&2
        rh_run_scenario "$scenario_id" || true
    done < <(rh_scenario_ids)
    finish_scenario_h
fi
# Every Scenario A has copied (hardlinked or real-copied) what it needed from D: its GB go here,
# its evidence stays. The verdict reads each scenario's rc back from the state directory.
if [[ -z "$PATCH_SKIP_REASON" ]]; then
    [[ "$MODE" == scenario ]] || purge_cold_cache
fi

# Gap 2 (RELEASE_SPEED_PLAN section 6): the frontend/docs arm64 legs were scanned and
# manifest-checked but never EXECUTED before Docker Hub; `smoke` probes only lite arm64, after
# publish. Run `nginx -t` in each of them on the arm64 host (`docker --context <ctx> run`), so an
# exec-format or wrong-base defect is caught before the push. The leg is a name in the LOCAL
# daemon (built with --load), so it is streamed to the remote daemon first (small nginx
# images). Prints "<outcome><TAB><detail>"; never exits the stage by itself.
HOST_ONLY=0
if [[ "${RELEASE_HOST_ARCH_ONLY:-}" == "1" || "${RELEASE_HOST_ARCH_ONLY:-}" == "true" ||
    -f "$REPO_ROOT/.release/${VERSION}/host-arch-only" ]]; then
    HOST_ONLY=1
fi
arm64_web_legs_outcome() {
    local ctx="${REMOTE_ARM64_CONTEXT:-remote-arm64}"
    local legs="$REPO_ROOT/.release/${VERSION}/legs.tsv"
    local component platform tag checked=0 why host
    local -a failed=() hosts=()
    if [[ -n "$PATCH_SKIP_REASON" ]]; then
        printf 'not-measured\t%s\n' "$PATCH_SKIP_REASON"; return
    fi
    if ((HOST_ONLY)); then
        printf 'not-measured\thost-arch-only build: no arm64 legs to run\n'; return
    fi
    if ! docker context inspect "$ctx" >/dev/null 2>&1; then
        printf "not-measured\tno '%s' docker context\n" "$ctx"; return
    fi
    if [[ ! -f "$legs" ]]; then
        printf 'not-measured\tno %s (run the build stage first)\n' "$legs"; return
    fi
    # The frontend names its REQUIRED upstreams literally (backend, minio) so a missing one stops
    # nginx at startup (frontend/nginx.conf; test_nginx_upstreams_exist_in_every_mode.py). A bare
    # container has none of them, so `nginx -t` would fail on name resolution, not on the image:
    # every name the configs proxy to literally is mapped to loopback, read from the very configs
    # the image is built from so the list cannot drift.
    while IFS= read -r host; do
        hosts+=(--add-host "${host}:127.0.0.1")
    done < <(grep -ohE 'proxy_pass https?://[A-Za-z0-9_.-]+' "$REPO_ROOT"/frontend/nginx*.conf \
        2>/dev/null | sed -E 's#.*://##' | sort -u)
    while IFS=$'\t' read -r component _ platform tag _; do
        [[ "$platform" == "linux/arm64" ]] || continue
        [[ "$component" == "frontend" || "$component" == "docs" ]] || continue
        checked=$((checked + 1))
        if ! docker save "$tag" | docker --context "$ctx" load >/dev/null 2>&1; then
            failed+=("${tag}: could not be loaded onto ${ctx}"); continue
        fi
        if ! why="$(docker --context "$ctx" run --rm ${hosts[@]+"${hosts[@]}"} "$tag" nginx -t 2>&1)"; then
            failed+=("${tag}: nginx -t failed on arm64: $(grep -m1 'emerg' <<<"$why" || true)")
        fi
    done <"$legs"
    if ((${#failed[@]})); then
        printf 'fail\t%s\n' "${failed[*]}"
    elif ((checked == 0)); then
        printf 'not-measured\tlegs.tsv lists no frontend/docs arm64 leg\n'
    else
        printf 'pass\t%d arm64 web leg(s) ran nginx -t\n' "$checked"
    fi
}

# The verdict inputs, read back from RH_STATE_DIR into the variables 65-rehearse.sh records.
rh_load_verdict() {
    fresh_rc="$(rh_read_rc A-std)"
    fp_tiny_rc="$(rh_read_rc A-tiny)"
    fp_small_rc="$(rh_read_rc A-small)"
    upgrade_rc="$(rh_upgrade_rc)"
    lite_rc="$(rh_read_rc C)"
    offline_rc="$(rh_read_rc O)"
    fp_teardown_rc="$(rh_teardown_rc)"
    lite_teardown_rc=0
    mapfile -t upgrade_sources < <(rh_upgrade_sources)
    UPGRADE_VARIANT_VERDICT_FILE="$RH_STATE_DIR/upgrade-variants.tsv"
    DEMO_LEG_VERDICT_FILE="$RH_STATE_DIR/demo-leg.tsv"
    if [[ "$(rh_read_rc H)" == 3 && ! -s "$RH_STATE_DIR/H.verdicts" ]]; then
        helm_cpu_rc=3
        helm_gpu_rc=3
    else
        read -r helm_cpu_rc helm_gpu_rc <"$RH_STATE_DIR/H.verdicts" 2>/dev/null || {
            helm_cpu_rc=3
            helm_gpu_rc=3
        }
    fi
    cold_rc="$(rh_read_rc D)"
    if [[ -z "${COLD_CACHE_ROOT:-}" && -s "$COLD_ROOT_FILE" ]]; then
        COLD_CACHE_ROOT="$(<"$COLD_ROOT_FILE")"
    fi
}

[[ -n "$PATCH_SKIP_REASON" ]] || rh_load_verdict

# Record each scenario against its declared criterion.
#
# `not-measured` is the right word for a scenario that never ran because an earlier
# teardown would not release the ports (rc 3): it did not fail, it was never attempted, and
# against a blocking criterion the library stops the stage exactly as a failure would. A
# declined confirmation (rc 4) is the operator's choice, so it is also not-measured rather
# than a failure of the release. A --patch waiver is the SAME "did not run" fact — rc stays
# 0 from the init above (nothing ran to fail), so the waiver reason must override rc, or a
# waived scenario would misreport as a pass.
scenario_outcome() {
    local rc="$1" patch_reason="${2:-}"
    if [[ -n "$patch_reason" ]]; then
        echo not-measured
        return
    fi
    case "$rc" in
        0) echo pass ;;
        3 | 4) echo not-measured ;;
        *) echo fail ;;
    esac
}
record fresh-install "$(scenario_outcome "$fresh_rc" "$PATCH_SKIP_REASON")" \
    "${PATCH_SKIP_REASON:-test-fresh-install.sh rc=$fresh_rc}" \
    "read the REPORT.md under its TEST_ROOT" "${PATCH_SKIP_REASON:+waived}"
# One criterion per footprint: the scenario's own exit code first, then a record for THIS commit. A run
# that passed but left no record (or a deleted one) is a fail, never a pass.
footprint_outcome() {
    local name="$1" rc="$2" word
    [[ -z "$PATCH_SKIP_REASON" ]] || {
        printf 'not-measured\t%s\n' "$PATCH_SKIP_REASON"; return
    }
    word="$(scenario_outcome "$rc" "")"
    [[ "$word" == pass ]] || {
        printf '%s\ttest-fresh-install.sh --footprint %s rc=%s\n' "$word" "$name" "$rc"; return
    }
    fpr_outcome "$FOOTPRINT_RECORDS" "$name" "$(git rev-parse --short HEAD)"
}
fp_standard_line="$(footprint_outcome standard "$fresh_rc")"
fp_tiny_line="$(footprint_outcome tiny "$fp_tiny_rc")"
fp_small_line="$(footprint_outcome small "$fp_small_rc")"
record footprint-tiny "${fp_tiny_line%%$'\t'*}" "${fp_tiny_line#*$'\t'}" \
    "read the REPORT.md and footprints.tsv of the --footprint tiny run" "${PATCH_SKIP_REASON:+waived}"
record footprint-small "${fp_small_line%%$'\t'*}" "${fp_small_line#*$'\t'}" \
    "read the REPORT.md and footprints.tsv of the --footprint small run" "${PATCH_SKIP_REASON:+waived}"
record footprint-standard "${fp_standard_line%%$'\t'*}" "${fp_standard_line#*$'\t'}" \
    "read the REPORT.md and footprints.tsv of Scenario A" "${PATCH_SKIP_REASON:+waived}"
# All three footprints measured for this commit: land the round's records where the docs generator
# reads them and regenerate the page, so the committed page shows numbers, not "not measured".
if [[ -z "$PATCH_SKIP_REASON" && "${fp_standard_line%%$'\t'*}" == pass &&
    "${fp_tiny_line%%$'\t'*}" == pass && "${fp_small_line%%$'\t'*}" == pass ]]; then
    fpr_publish "$FOOTPRINT_RECORDS" "$REPO_ROOT/docs-site/docs/operations/_generated/footprints.tsv" &&
        "$REPO_ROOT/backend/venv/bin/python" "$REPO_ROOT/scripts/build/generate-footprints-page.py" ||
        echo "rehearse: could not publish the footprint records to the docs page" >&2
fi
# The stock chain's proof of a stock install on stock names and ports (plan 7.1).
if [[ -n "$PATCH_SKIP_REASON" ]]; then
    stock_line="not-measured"$'\t'"$PATCH_SKIP_REASON"
else
    stock_line="$(rh_stock_install_outcome)"
fi
record stock-install-on-stock-ports "${stock_line%%$'\t'*}" "${stock_line#*$'\t'}" \
    "read diagnostics/published.tsv under Scenario A-std's run root" "${PATCH_SKIP_REASON:+waived}"
record upgrade-from-previous "$(scenario_outcome "$upgrade_rc" "$PATCH_SKIP_REASON")" \
    "${PATCH_SKIP_REASON:-test-upgrade.sh rc=$upgrade_rc}" \
    "read the REPORT.md under its TEST_ROOT" "${PATCH_SKIP_REASON:+waived}"
# Scenario B's variants: pass only when EVERY source release reported the variant and none failed. A
# source with no line (phase 17b never ran, or --no-variants) is not-measured, never a pass.
variant_outcome() {
    local src variant line failed=() missing=()
    [[ -z "$PATCH_SKIP_REASON" ]] || {
        printf 'not-measured\t%s\n' "$PATCH_SKIP_REASON"; return
    }
    ((${#upgrade_sources[@]})) || {
        printf 'not-measured\tScenario B listed no upgrade source\n'; return
    }
    for src in "${upgrade_sources[@]}"; do
        for variant in "$@"; do
            line=""
            [[ -s "$UPGRADE_VARIANT_VERDICT_FILE" ]] &&
                line="$(awk -F'\t' -v v="$variant" -v s="$src" '$1 == v && $2 == s { l = $0 } END { print l }' "$UPGRADE_VARIANT_VERDICT_FILE")"
            if [[ -z "$line" ]]; then
                missing+=("${variant} from ${src}")
            elif [[ "$(cut -f3 <<<"$line")" != pass ]]; then
                failed+=("${variant} from ${src}: $(cut -f4 <<<"$line")")
            fi
        done
    done
    if ((${#failed[@]})); then
        printf 'fail\t%s\n' "${failed[*]}"
    elif ((${#missing[@]})); then
        printf 'not-measured\tno verdict for %s\n' "${missing[*]}"
    else
        printf 'pass\t%s from %s\n' "$*" "${upgrade_sources[*]}"
    fi
}
b_doc_line="$(variant_outcome doc-unset doc-pinned)"
b_legacy_line="$(variant_outcome legacy)"
record upgrade-b-doc "${b_doc_line%%$'\t'*}" "${b_doc_line#*$'\t'}" \
    "read the B-doc rows of Scenario B's REPORT.md" "${PATCH_SKIP_REASON:+waived}"
record upgrade-b-legacy "${b_legacy_line%%$'\t'*}" "${b_legacy_line#*$'\t'}" \
    "read the B-legacy rows of Scenario B's REPORT.md" "${PATCH_SKIP_REASON:+waived}"
record lite-mode "$(scenario_outcome "$lite_rc" "$PATCH_SKIP_REASON")" \
    "${PATCH_SKIP_REASON:-test-lite-mode.sh rc=$lite_rc}" \
    "read the REPORT.md under its TEST_ROOT" "${PATCH_SKIP_REASON:+waived}"

# The demo leg of Scenario C. Empty/absent verdict = the leg never ran = not-measured, never a pass.
demo_leg_outcome() {
    local line=""
    [[ -z "$PATCH_SKIP_REASON" ]] || {
        printf 'not-measured\t%s\n' "$PATCH_SKIP_REASON"; return
    }
    [[ -n "${DEMO_LEG_VERDICT_FILE:-}" && -s "$DEMO_LEG_VERDICT_FILE" ]] && line="$(tail -n 1 "$DEMO_LEG_VERDICT_FILE")"
    case "${line%%$'\t'*}" in
        pass | fail) printf '%s\n' "$line" ;;
        *) printf 'not-measured\tScenario C wrote no demo-leg verdict\n' ;;
    esac
}
demo_line="$(demo_leg_outcome)"
record lite-demo-overlay "${demo_line%%$'\t'*}" "${demo_line#*$'\t'}" \
    "read the demo leg lines of Scenario C's REPORT.md" "${PATCH_SKIP_REASON:+waived}"
record offline-install "$(scenario_outcome "$offline_rc" "$PATCH_SKIP_REASON")" \
    "${PATCH_SKIP_REASON:-test-offline-install.sh rc=$offline_rc}" \
    "read the REPORT.md under the ot-reltest-o TEST_ROOT" "${PATCH_SKIP_REASON:+waived}"
# Scenario H: one criterion per install. rc 3 (a tool, the host, the GPU or the legs missing) is
# not-measured, which blocks like a failure: a release that ships the chart needs both green.
record helm-cpu-install "$(scenario_outcome "$helm_cpu_rc" "$PATCH_SKIP_REASON")" \
    "${PATCH_SKIP_REASON:-deploy/helm/tests/install-cpu.sh rc=$helm_cpu_rc}" \
    "read the Scenario H (cpu) output and .claude/tmp/helm-logs/<cluster>/" "${PATCH_SKIP_REASON:+waived}"
record helm-gpu-install "$(scenario_outcome "$helm_gpu_rc" "$PATCH_SKIP_REASON")" \
    "${PATCH_SKIP_REASON:-deploy/helm/tests/install-gpu.sh rc=$helm_gpu_rc}" \
    "reserve an idle GPU, set OT_HELM_GPU_UUID, and read the Scenario H (gpu) output" "${PATCH_SKIP_REASON:+waived}"

# Scenario D, one criterion per question so a red one names what broke. Each reads the
# scenario's evidence through the oracle; a missing file is not-measured, never a pass.
# --- BEGIN cold-cache-record ---
cold_outcome() {
    local criterion="$1" line
    if [[ -n "$PATCH_SKIP_REASON" ]]; then
        printf 'not-measured\t%s\n' "$PATCH_SKIP_REASON"
        return
    fi
    if [[ -z "$COLD_CACHE_ROOT" ]]; then
        printf 'not-measured\tScenario D did not run\n'
        return
    fi
    if ! line="$(python3 "$COLD_CACHE_ORACLE" outcome --root "$COLD_CACHE_ROOT" --criterion "$criterion")"; then
        printf 'not-measured\tthe cold-cache oracle could not read %s\n' "$COLD_CACHE_ROOT"
        return
    fi
    printf '%s\n' "$line"
}
cold_fix="read $COLD_CACHE_ROOT/REPORT.md and groups/<group>.log"
# The stage's exit code must agree with what is recorded. D's own exit status normally does,
# but the evidence is the authority: a scenario that exited 0 having written no TSV (or a
# failing one) must not leave this stage at 0 beside a blocking criterion it failed.
cold_derived=0
cold_tally() {
    case "${1%%$'\t'*}" in
        fail) cold_derived=1 ;;
        not-measured) ((cold_derived == 1)) || cold_derived=3 ;;
    esac
}
cold_line="$(cold_outcome download)"
cold_tally "$cold_line"
record cold-cache-model-download "${cold_line%%$'\t'*}" "${cold_line#*$'\t'}" "$cold_fix" "${PATCH_SKIP_REASON:+waived}"
cold_line="$(cold_outcome weights)"
cold_tally "$cold_line"
record cold-cache-weights-present "${cold_line%%$'\t'*}" "${cold_line#*$'\t'}" "$cold_fix" "${PATCH_SKIP_REASON:+waived}"
# A --patch waiver is recorded waived (a warning), exactly like A-C, and moves no exit code.
if [[ -z "$PATCH_SKIP_REASON" && $cold_rc -eq 0 ]]; then
    cold_rc=$cold_derived
fi
# --- END cold-cache-record ---

# Gap 2: blocking. An unreachable arm64 host blocks; the recorded override is --force-rehearse "reason".
arm64_line="$(arm64_web_legs_outcome)"
arm64_waiver="${PATCH_SKIP_REASON:+waived}"
((HOST_ONLY)) && arm64_waiver=waived
record arm64-web-legs-run "${arm64_line%%$'\t'*}" "${arm64_line#*$'\t'}" \
    "make the arm64 host reachable (docker context remote-arm64) and re-run rehearse, or --force-rehearse \"reason\" (recorded in the ledger)" "$arm64_waiver"

# Both halves of the contract: every declared criterion was recorded above.
criteria_assert_all_checked

# The VERDICT is still this stage's own, not the criteria library's counters.
#
# Preserve the shared exit-code contract rather than flattening everything to 1. An operator
# who declines a scenario's `I UNDERSTAND` prompt has ABORTED (4); a teardown that would not
# release its ports is an unmet PRECONDITION (3). Collapsing both into "gate failed" told
# every caller — release.sh's ledger and scripts/test/test-matrix.sh's leg 3 alike — that a
# rehearsal had run and failed, when none had run at all. `record` above reports; it
# deliberately does not decide the exit code, so declaring criteria did not change 0/1/3/4.
rc=0
if [[ $fresh_rc -eq 4 || $upgrade_rc -eq 4 || $lite_rc -eq 4 || $offline_rc -eq 4 || $lite_teardown_rc -eq 4 || $fp_teardown_rc -eq 4 || $fp_tiny_rc -eq 4 || $fp_small_rc -eq 4 || $cold_rc -eq 4 || $helm_cpu_rc -eq 4 || $helm_gpu_rc -eq 4 ]]; then
    rc=4
elif [[ $fresh_rc -eq 3 || $upgrade_rc -eq 3 || $lite_rc -eq 3 || $offline_rc -eq 3 || $lite_teardown_rc -eq 3 || $fp_teardown_rc -eq 3 || $fp_tiny_rc -eq 3 || $fp_small_rc -eq 3 || $cold_rc -eq 3 || $helm_cpu_rc -eq 3 || $helm_gpu_rc -eq 3 ]]; then
    rc=3
elif [[ $fresh_rc -ne 0 || $upgrade_rc -ne 0 || $lite_rc -ne 0 || $offline_rc -ne 0 || $lite_teardown_rc -ne 0 || $fp_teardown_rc -ne 0 || $fp_tiny_rc -ne 0 || $fp_small_rc -ne 0 || $cold_rc -ne 0 || $helm_cpu_rc -ne 0 || $helm_gpu_rc -ne 0 ]]; then
    rc=1
fi
[[ $rc -eq 0 ]] && echo -e "${GREEN}all six scenarios passed${NC}" >&2

if [[ "$JSON_OUT" == "true" ]]; then
    printf '{"stage":"rehearse","version":"%s","status":"%s","criteria":[%s],"next":%s}\n' \
        "$VERSION" "$([[ $rc -eq 0 ]] && echo pass || echo fail)" \
        "$(criteria_json)" \
        "$([[ $rc -eq 0 ]] && echo '["restart the dev stack, then tag"]' || echo '["read the REPORT.md under each TEST_ROOT"]')"
fi
exit $rc
