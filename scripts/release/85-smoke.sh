#!/bin/bash
# shellcheck disable=SC2329 # the cleanup function is installed with `trap` and ShellCheck 0.12 reports a trap handler as never invoked when the script also calls `exit` (inventory/shell.md F6)
# Install from Docker Hub and verify capability, post-publish.
#
# This is the first stage that tests what a user will actually pull, rather than
# what was built locally. issue #680's whole point is that "the manifest exists"
# and "reports a version string" are NOT the same claim as "has the capability its
# repository/tag promises". This stage asserts CAPABILITY, per component:
#
#   backend, lite: torch is ABSENT. The backend no longer carries torch (every ML path runs in
#         the engine), so a torch that is importable means a requirements file regressed. The old
#         `torch.version.cuda` probe cannot run at all any more: `import torch` fails, which the
#         probe correctly refuses to read as a capability.
#   engine: the shipped native binary runs on this architecture (`ot-engine --version`, the
#         wrong-arch-ELF detector diar-server used to be), and, once the install smoke stack is
#         up, the engine's own `/healthz` reports its roles (read through the backend's engine
#         client, which holds the bearer secret).
#
# `lite` ships both architectures, so its arm64 leg is checked over the remote builder's docker
# context when available. The engine ships amd64 only (`list-platforms`).
#
# Exit: 0 verified · 1 failed · 3 live stack running

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT" || exit 2

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"
REMOTE_CTX="${REMOTE_ARM64_CONTEXT:-remote-arm64}"
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'
: "${VERSION:?85-smoke.sh needs a version}"

# Severities from release-criteria.yaml; outcomes from here. Bidirectional — see
# criteria-lib.sh. Exported because the consumer lives across a file boundary.
export STAGE_ID=smoke
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"
# shellcheck source=scripts/release/live-stack-lib.sh
source "$SCRIPT_DIR/live-stack-lib.sh"
# shellcheck source=scripts/lib/image-signing.sh
source "$REPO_ROOT/scripts/lib/image-signing.sh"
# shellcheck source=scripts/release/published-repos.sh
source "$SCRIPT_DIR/published-repos.sh"
export IMGSIGN_DRY_RUN=false

fail=0

# Per-criterion tallies. Three separate properties are asserted per image and they are NOT
# interchangeable — a probe that could not RUN, a probe that ran and disagreed with the
# declared capability, and a wrong-architecture engine binary are three different
# findings. Collapsing them into `fail` is what would let criteria[] say only "smoke failed".
probe_ran=0
probe_unrunnable=()
cap_checked=0
cap_mismatch=()
engine_checked=0
engine_wrong=()

# --- BEGIN smoke-capability-probe ---
# Run the torch-absence probe inside an image (optionally over a remote docker context).
assert_no_torch() {
    local label="$1" img="$2" ctx="$3"

    # `img` is the `repo@sha256:...` the signature check below verified, never a tag. A repo
    # whose digest could not be read or did not verify has no entry, and is not executed.
    if [[ -z "$img" ]]; then
        echo -e "${RED}FAIL  ${label}: no verified digest to run — this is 'not verified', not 'torch-free'${NC}" >&2
        probe_unrunnable+=("$label")
        fail=1
        return 1
    fi

    local ctx_args=()
    [[ -n "$ctx" ]] && ctx_args=(--context "$ctx")

    # ⚠️ The exit code is load-bearing: an image that could not run AT ALL (wrong-arch ELF, no
    # python3, failed pull) prints nothing, and "could not check" must never look like "checked
    # and correct" (issue #681's rule). Capture rc, keep stderr, fail on a bad run.
    #
    # ⚠️ PULL SEPARATELY, and never merge docker's own chatter into the probe's answer: with
    # `--pull always ... 2>&1` docker's "Status: Downloaded newer image" landed in the same
    # capture as the container's stdout and was read as the probe's value (v0.5.0 smoke run).
    local pull_out pull_rc=0
    pull_out=$(docker "${ctx_args[@]}" pull -q "$img" 2>&1) || pull_rc=$?
    if [[ $pull_rc -ne 0 ]]; then
        echo -e "${RED}FAIL  ${label}: could NOT pull ${img} (docker rc=${pull_rc}) — this is 'not verified', not 'torch-free'${NC}" >&2
        echo "      ${pull_out}" >&2
        probe_unrunnable+=("$label")
        fail=1
        return 1
    fi

    # stdout ONLY (stderr captured separately), plus a SENTINEL prefix so that "torch is
    # absent" and "the probe printed nothing at all" are different strings. `find_spec` does
    # not import the package, so a half-installed torch cannot crash the probe into a false "absent".
    local run_out run_rc=0 run_err err_file
    # Registered prefix (scripts/lib/test_artifact_sweep.py TEST_TMP_SPECS): removed two lines
    # down, swept if an interrupt lands inside the multi-minute docker run (issue #1195).
    err_file=$(mktemp -t ot-release-smoke-probe.XXXXXX)
    run_out=$(docker "${ctx_args[@]}" run --rm -e NVIDIA_VISIBLE_DEVICES=void "$img" \
        python3 -c 'import importlib.util as u; print("TORCH:" + ("present" if u.find_spec("torch") else "absent"))' \
        2>"$err_file") || run_rc=$?
    run_err=$(cat "$err_file")
    rm -f "$err_file"
    if [[ $run_rc -ne 0 ]]; then
        echo -e "${RED}FAIL  ${label}: could NOT run the capability probe (docker rc=${run_rc}) — this is 'not verified', not 'torch-free'${NC}" >&2
        echo "      ${run_err}" >&2
        probe_unrunnable+=("$label")
        fail=1
        return 1
    fi

    # `tail` reads to EOF, so this pipeline cannot SIGPIPE its producer (scripts/CLAUDE.md's
    # pipefail rule). `grep` exiting 1 on no match is handled by the emptiness check below.
    local torch_line
    torch_line=$(printf '%s\n' "$run_out" | tr -d '\r' | grep '^TORCH:' | tail -n 1) || true
    if [[ -z "$torch_line" ]]; then
        echo -e "${RED}FAIL  ${label}: probe exited 0 but printed no TORCH: line — 'not verified', not 'torch-free'${NC}" >&2
        echo "      stdout: ${run_out}" >&2
        echo "      stderr: ${run_err}" >&2
        probe_unrunnable+=("$label")
        fail=1
        return 1
    fi
    probe_ran=$((probe_ran + 1))

    cap_checked=$((cap_checked + 1))
    if [[ "${torch_line#TORCH:}" == "absent" ]]; then
        echo -e "${GREEN}PASS  ${label}: torch is absent (the backend carries no ML framework)${NC}" >&2
    else
        echo -e "${RED}FAIL  ${label}: torch is importable — a requirements file reintroduced it${NC}" >&2
        cap_mismatch+=("${label}: image ships torch")
        fail=1
    fi
}

# The engine's shipped binary must execute on this architecture: the wrong-arch-ELF detector
# (#680) that `diar-server provision-models` was before the engine replaced it. `--version` needs
# no GPU, no models and no config; the GPU is hidden so a CUDA image cannot attach a card.
assert_engine_binary_runs() {
    local label="$1" img="$2"
    if [[ -z "$img" ]]; then
        echo -e "${RED}FAIL  ${label}: no verified digest to run${NC}" >&2
        engine_wrong+=("${label}: no verified digest")
        fail=1
        return 1
    fi
    local pull_rc=0 out rc=0
    docker pull -q "$img" >/dev/null 2>&1 || pull_rc=$?
    if [[ $pull_rc -ne 0 ]]; then
        echo -e "${RED}FAIL  ${label}: could NOT pull ${img} (docker rc=${pull_rc})${NC}" >&2
        engine_wrong+=("${label}: pull rc=${pull_rc}")
        fail=1
        return 1
    fi
    out=$(docker run --rm -e NVIDIA_VISIBLE_DEVICES=void --entrypoint ot-engine "$img" --version 2>/dev/null) || rc=$?
    engine_checked=$((engine_checked + 1))
    if [[ $rc -eq 0 && "$out" == ot-engine* ]]; then
        echo -e "${GREEN}PASS  ${label}: ${out//$'\r'/} runs on this architecture${NC}" >&2
    else
        echo -e "${RED}FAIL  ${label}: 'ot-engine --version' exited ${rc} — possible wrong-arch binary (#680)${NC}" >&2
        engine_wrong+=("${label}: rc=${rc}")
        fail=1
    fi
}

# The engine reports its roles on `/healthz` once the install smoke stack is up. Read through the
# backend container's own engine client (it holds the bearer secret and the engine's URL), so the
# answer is the engine's, not this script's reading of a port. A role list that is empty, or a
# body that does not name `ot-engine`, is a fail: "reachable" is not "capable".
assert_engine_roles() {
    local project="$1" backend_ctr out=""
    backend_ctr=$(docker ps -q --filter "label=com.docker.compose.project=${project}" \
        --filter "label=com.docker.compose.service=backend" | head -n 1) || true
    if [[ -z "$backend_ctr" ]]; then
        record engine-roles-reported not-measured "no backend container in project ${project}" \
            "the install smoke stack was not up when the engine was probed"
        fail=1
        return 1
    fi
    # Bounded: the engine may still be loading when the stack reports up. 12 x 5 s.
    for _ in $(seq 1 12); do
        out=$(docker exec "$backend_ctr" python3 -c \
            'import json; from app.engine_client.health import engine_health; h = engine_health(); print("ENGINE:" + json.dumps({"engine": h.get("engine"), "roles": sorted(h.get("roles") or {})}))' \
            2>/dev/null | tr -d '\r' | grep '^ENGINE:' | tail -n 1) || true
        [[ "$out" == *'"engine": "ot-engine"'* && "$out" != *'"roles": []'* ]] && break
        sleep 5
    done
    if [[ "$out" == *'"engine": "ot-engine"'* && "$out" != *'"roles": []'* ]]; then
        record engine-roles-reported pass "${out#ENGINE:}"
    else
        record engine-roles-reported fail "engine /healthz did not report roles: ${out:-<no answer>}" \
            "docker logs the ot-engine container of ${project}; GET /healthz must name ot-engine and its roles"
        fail=1
        return 1
    fi
}
# --- END smoke-capability-probe ---

# ── Published signatures ───────────────────────────────────────────────────
# Verified BEFORE any published image is pulled and run below: an image that does not verify
# against the committed public keys must not be executed. Needs only the pinned cosign and
# security/keys/*.pub, no secret. Same helper `promote` uses for :latest.
#
# The tag is resolved to its index digest once; that digest is what is verified and what the
# probes below pull and run (smoke_verified_ref), so a tag that moves after the check cannot
# change which image was executed.
# --- BEGIN verify-published-signatures ---
declare -A smoke_verified_ref=()
sig_repos_tsv="$(release_published_repos_or_die)" || exit 3
sig_platform_tsv="$(./scripts/build/docker-build-push.sh list-platforms)" || sig_platform_tsv=""
sig_checked=0
sig_bad=()
att_checked=0
att_bad=()
if ! imgsign_verify_ready; then
    record published-signatures-verify not-measured "${IMGSIGN_PROBLEMS[*]}" \
        "scripts/ops/install-cosign.sh; commit a public key in security/keys/"
    record sbom-attestations-verify not-measured "${IMGSIGN_PROBLEMS[*]}"
    fail=1
else
    while IFS=$'\t' read -r sig_component sig_img; do
        [[ -n "$sig_img" ]] || continue
        sig_checked=$((sig_checked + 1))
        sig_digest="$(imgsign_digest_of "${sig_img}:${VERSION}")"
        if [[ ! "$sig_digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
            sig_bad+=("${sig_img}:${VERSION} (registry digest unreadable)")
        elif imgsign_verify_ref "${sig_img}@${sig_digest}"; then
            smoke_verified_ref["$sig_component"]="${sig_img}@${sig_digest}"
        else
            sig_bad+=("${sig_img}@${sig_digest}")
        fi
    done <<<"$sig_repos_tsv"
    while IFS=$'\t' read -r _att_component att_ref; do
        [[ -n "$att_ref" ]] || continue
        att_checked=$((att_checked + 1))
        imgsign_verify_attestation "$att_ref" || att_bad+=("$att_ref")
    done < <(imgsign_leg_refs "$VERSION" "$sig_repos_tsv" "$sig_platform_tsv")

    if ((${#sig_bad[@]})); then
        record published-signatures-verify fail "do not verify: ${sig_bad[*]}" \
            "./scripts/release/release.sh publish ${VERSION} --yes   # re-sign; check COSIGN_KEY is a key in security/keys/*.pub"
        fail=1
    elif ((sig_checked == 0)); then
        record published-signatures-verify not-measured "no published repo was checked"
        fail=1
    else
        record published-signatures-verify pass "${sig_checked} index(es) verify against security/keys/*.pub"
    fi
    if ((${#att_bad[@]})); then
        record sbom-attestations-verify fail "do not verify: ${att_bad[*]}"
    elif ((att_checked == 0)); then
        record sbom-attestations-verify not-measured "no leg tag was checked"
    else
        record sbom-attestations-verify pass "${att_checked} leg SBOM attestation(s) verify"
    fi
fi
# --- END verify-published-signatures ---

echo -e "${BLUE}amd64: backend image carries no torch${NC}" >&2
assert_no_torch "backend-amd64" "${smoke_verified_ref[backend]:-}" ""

echo -e "${BLUE}amd64: lite image carries no torch${NC}" >&2
assert_no_torch "lite-amd64" "${smoke_verified_ref[lite]:-}" ""

echo -e "${BLUE}amd64: engine binary runs${NC}" >&2
assert_engine_binary_runs "engine-amd64" "${smoke_verified_ref[engine]:-}"

if docker context inspect "$REMOTE_CTX" >/dev/null 2>&1; then
    echo -e "${BLUE}arm64: lite image carries no torch (over ${REMOTE_CTX})${NC}" >&2
    arm_rc=0
    assert_no_torch "lite-arm64" "${smoke_verified_ref[lite]:-}" "$REMOTE_CTX" || arm_rc=$?
    if ((arm_rc == 0)); then
        record lite-arm64-checked pass "probed over ${REMOTE_CTX}"
    else
        record lite-arm64-checked fail "the arm64 lite probe could not run over ${REMOTE_CTX}"
    fi
else
    # `warn` severity in release-criteria.yaml, matching the SKIP this has always printed.
    # Substantively this is the pipeline's weakest link — arm64 lite is the ONLY backend an
    # arm64 host can install, since opentranscribe.sh defaults arm64 to DEPLOYMENT_MODE=lite —
    # so an operator without the context ships it unexercised. Recording it as not-measured is
    # what makes that visible in criteria[] instead of only in a SKIP line.
    record lite-arm64-checked not-measured "no '${REMOTE_CTX}' docker context" \
        "docker context create ${REMOTE_CTX} --docker host=ssh://user@<arm64-host>"
    echo -e "${YELLOW}SKIP  no '${REMOTE_CTX}' docker context — lite arm64 unverified${NC}" >&2
fi
# backend and engine have no arm64 leg (`list-platforms`) — do NOT probe them over $REMOTE_CTX.

# ── amd64: the documented one-liner, against Docker Hub ────────────────────
# Filter by compose project label, not a name prefix -- see 10-preflight.sh's
# live-stack check for why a naive prefix match false-positives on unrelated
# containers (e.g. "opentranscribe-homepage").
#
# Captured rather than piped into `grep -q`: under `set -o pipefail` grep -q closes the pipe
# on its first match and `docker ps` can die with SIGPIPE, so the pipeline reports failure and
# a stack that IS up reads as an all-clear — the guard inverts exactly when it matters. Same
# fix as 65-rehearse.sh's live-stack check.
# A running dev/stock stack is stopped here under the SAME approval rule as `rehearse`
# (live-stack-lib.sh: --yes, RELEASE_AUTO_STOP_STACK=true, or a prompt) and restored when this
# stage ends. Before this, `release.sh run X --yes` could never pass `smoke` after `rehearse`
# without a manual `./opentr.sh stop`. Without approval the refusal below stands (exit 3).
# A stack `rehearse` left down on purpose (RELEASE_DEFER_STACK_RESTORE) is restored at exit.
SMOKE_STOPPED_STACK=false
smoke_live_names="$(lsl_live_stack_names)"
if [[ -n "$smoke_live_names" ]] && lsl_approved_to_stop "$smoke_live_names" "the Hub install smoke"; then
    if lsl_stop_stack; then
        SMOKE_STOPPED_STACK=true
    else
        record live-stack-stopped fail "$LSL_FAIL_REASON" "$LSL_FAIL_FIX"
        echo -e "${RED}${LSL_FAIL_REASON}; not proceeding (${LSL_FAIL_FIX}).${NC}" >&2
        exit 3
    fi
fi
restore_dev_stack_after_smoke() {
    local stopped="$SMOKE_STOPPED_STACK"
    SMOKE_STOPPED_STACK=false # idempotent: runs from the EXIT trap too
    RELEASE_DEFER_STACK_RESTORE=0 lsl_restore_after_stage "$VERSION" "$stopped"
}
# Armed BEFORE the refusals below: a stack stopped here must come back on every exit path.
trap restore_dev_stack_after_smoke EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

blocking_names="$(docker ps --filter 'label=com.docker.compose.project=opentranscribe' --format '{{.Names}}')"
if [[ -n "$blocking_names" ]]; then
    # `${var%%$'\n'*}` instead of `| head -n1` — no pipe, so nothing here can SIGPIPE
    # (scripts/CLAUDE.md's rule; $blocking_names is already a fully-captured string).
    blocking_container="${blocking_names%%$'\n'*}"
    # Resolve the ACTUAL blocking stack's directory rather than assuming it is this
    # dev checkout (issue #939): `./opentr.sh stop` only stops the stack started from
    # $REPO_ROOT. A leftover from scripts/release-tests/test-fresh-install.sh (or any
    # other opentranscribe.sh install) carries the SAME compose project label
    # ("opentranscribe") but lives elsewhere and is started/stopped through its own
    # copy of opentranscribe.sh, not opentr.sh.
    blocking_dir="$(docker inspect "$blocking_container" \
        --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' 2>/dev/null || true)"
    if [[ -n "$blocking_dir" && "$blocking_dir" != "$REPO_ROOT" ]]; then
        hint="cd ${blocking_dir} && ./opentranscribe.sh stop"
    else
        # Either this IS the dev checkout, or the label could not be read (older
        # docker/compose, or the container predates the working_dir label) --
        # fall back to the one hint that is always safe to print.
        hint="./opentr.sh stop"
    fi
    record live-stack-stopped fail "the live stack is running (blocking container: ${blocking_container}, dir: ${blocking_dir:-unknown})" "$hint"
    echo -e "${RED}live stack running (${blocking_container}, dir: ${blocking_dir:-unknown}) — the Hub install smoke needs it stopped: ${hint}${NC}" >&2
    if [[ "$JSON_OUT" == "true" ]]; then
        printf '{"stage":"smoke","version":"%s","status":"fail","criteria":[%s],"next":["%s"]}\n' \
            "$VERSION" "$(criteria_json)" "$hint"
    fi
    # Exit 3 (precondition unmet) as before, and deliberately NOT through
    # criteria_assert_all_checked: the install smoke never ran, so its criteria are genuinely
    # unchecked, and the library's exit 2 would bury the real reason behind a wiring error.
    exit 3
fi

# The label filter above sees only the `opentranscribe` project. Any other stack holding the
# stock ports (an `otfresh-*` test stack, the `transcribe-app` dev stack) would otherwise reach
# the guardrails and fail as a scenario FAIL (exit 1) rather than an unmet precondition.
# --- BEGIN stock-port-owners-check ---
# shellcheck source=scripts/lib/stock-port-owners.sh
source "$REPO_ROOT/scripts/lib/stock-port-owners.sh"
stock_port_state=0
stock_port_check || stock_port_state=$?
if [[ "$stock_port_state" -eq 1 ]]; then
    record live-stack-stopped fail "$STOCK_PORT_SUMMARY" "$STOCK_PORT_FIX"
    echo -e "${RED}${STOCK_PORT_SUMMARY}${NC}" >&2
    echo -e "${RED}  the Hub install smoke needs them free — stop it with: ${STOCK_PORT_FIX}${NC}" >&2
    if [[ "$JSON_OUT" == "true" ]]; then
        printf '{"stage":"smoke","version":"%s","status":"fail","criteria":[%s],"next":["%s"]}\n' \
            "$VERSION" "$(criteria_json)" "${STOCK_PORT_FIX//\"/\'}"
    fi
    exit 3
fi
# --- END stock-port-owners-check ---
record live-stack-stopped pass

# Tear down the install-smoke stack + everything it created -- on the happy path,
# on a hard install failure, AND on interruption (Ctrl-C / a CI job timeout killing
# this script mid phase). Without this, every smoke run left both the installed
# stack and its named volumes behind (issue #939): a re-run failed
# live-stack-stopped against the previous run's still-running containers, and
# after stopping those by hand, failed the stale-volume guardrail against the
# previous run's opentranscribe_{postgres,minio,redis,opensearch,flower}_data --
# one smoke defect costing three cycles, two of them pure harness residue.
#
# `--cleanup` reuses `gr_cleanup`'s existing, already-tested ownership-stamp
# mechanism (scripts/release-tests/lib/guardrails.sh): `test-fresh-install.sh`'s
# own phase 00 preflight (`gr_stamp_owned_resources`) already records exactly
# which stock-named volumes existed BEFORE this run, so `--cleanup` removes only
# what THIS run created and leaves anything pre-existing alone -- the same
# distinction issue #939 asks for, already built, just never invoked from here.
# Same trap shape as 65-rehearse.sh's `teardown_scenario_stack_on_interrupt`.
install_smoke_started=false
cleanup_install_smoke() {
    [[ "$install_smoke_started" == "true" ]] || return 0
    install_smoke_started=false # idempotent: the EXIT trap fires after an explicit call too
    echo -e "${BLUE}tearing down the install-smoke stack...${NC}" >&2
    if ! ./scripts/release-tests/test-fresh-install.sh --cleanup >&2; then
        echo -e "${YELLOW}install-smoke cleanup reported a problem -- check for leftover ot-reltest-fresh resources${NC}" >&2
    fi
}
# A handler that merely returns hands control back to the interrupted script, which would
# carry on against the stack it just tore down; INT/TERM must end the run (EXIT then cleans up).
smoke_exit() {
    cleanup_install_smoke
    restore_dev_stack_after_smoke
}
trap smoke_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo -e "${BLUE}amd64: fresh install pulling :${VERSION} from Docker Hub${NC}" >&2
install_smoke_started=true
install_rc=0
USE_HUB_IMAGES=true LOCAL_IMAGE_TAG="$VERSION" \
    ./scripts/release-tests/test-fresh-install.sh --yes --force || install_rc=$?
if ((install_rc == 0)); then
    record hub-fresh-install pass
    # The stack is up and not yet torn down: the one moment the engine can be asked for its roles.
    # Under the installer's compose project, not TEST_PROJECT_NAME (a cleanup label namespace):
    # GR_SCENARIO_PROJECT is scenario-targeting.sh's one statement of it.
    smoke_project="$(env TEST_SCENARIO=fresh-install REPO_ROOT="$REPO_ROOT" bash -c \
        'source "$1" && printf %s "$GR_SCENARIO_PROJECT"' _ \
        "$REPO_ROOT/scripts/release-tests/lib/scenario-targeting.sh")" || smoke_project=""
    assert_engine_roles "${smoke_project:-opentranscribe}" || true
else
    record hub-fresh-install fail "test-fresh-install.sh exited $install_rc against :$VERSION" \
        "read the REPORT.md under its TEST_ROOT"
    record engine-roles-reported not-measured "the install smoke stack did not come up" \
        "read the REPORT.md under its TEST_ROOT"
    fail=1
fi
cleanup_install_smoke

# The per-image properties, each its own criterion. `capability-probe-ran` is separate
# from `declared-capability-matches` on purpose: an image that cannot execute at all prints an
# empty string too, so folding them together turns "could not check" into "torch-free
# confirmed" — the #680 failure mode with a green tick, in the stage whose job is to catch it.
if ((${#probe_unrunnable[@]})); then
    record capability-probe-ran fail "probe could not run for: ${probe_unrunnable[*]}" \
        "check the pull succeeded and the image is the right architecture"
elif ((probe_ran == 0)); then
    record capability-probe-ran not-measured "no image was probed at all"
else
    record capability-probe-ran pass "$probe_ran image(s) probed"
fi

if ((${#cap_mismatch[@]})); then
    record declared-capability-matches fail "${cap_mismatch[*]}"
elif ((cap_checked == 0)); then
    record declared-capability-matches not-measured "no probe produced a value to compare"
else
    record declared-capability-matches pass "$cap_checked image(s) carry no torch"
fi

if ((${#engine_wrong[@]})); then
    record engine-binary-runs fail "${engine_wrong[*]}" \
        "expected 'ot-engine --version' to exit 0; 126/127 means a wrong-architecture binary (#680)"
elif ((engine_checked == 0)); then
    record engine-binary-runs not-measured "the engine binary was never executed"
else
    record engine-binary-runs pass "$engine_checked engine image(s) ran ot-engine"
fi

# Both halves of the contract. Reachable on both outcomes.
criteria_assert_all_checked

if [[ "$JSON_OUT" == "true" ]]; then
    printf '{"stage":"smoke","version":"%s","status":"%s","criteria":[%s],"next":%s}\n' \
        "$VERSION" "$([[ $fail -eq 0 ]] && echo pass || echo fail)" "$(criteria_json)" \
        "$([[ $fail -eq 0 ]] && echo '["promote"]' || echo '["do NOT promote :latest"]')"
fi
exit $fail
