#!/bin/bash
# Sourced by 65-rehearse.sh: the rehearsal's scenarios as named units, so a scheduler can run each
# on its own (`65-rehearse.sh --scenario <id>`) and one call records the verdict
# (`65-rehearse.sh --verdict-only`); a plain `65-rehearse.sh` runs them all in order. Defines
# functions only; needs the caller's REPO_ROOT, VERSION, colours, rehearse_timed, teardown_scenario,
# run_and_record_scenario_d and run_scenario_h_foreground. 65-rehearse.sh reads the state back for its verdict.
#
# Ids (docs-site/docs/developer-guide/release-rehearsals.md, "Scenario order"):
#   D          Scenario D, the cold-cache model download (no stack, no port)
#   B-stock    Scenario B from the NEWEST source release, under stock names and ports
#   A-std      Scenario A, standard footprint, stock (after B-stock: the one stock chain, plan 7.1)
#   A-tiny     Scenario A, tiny footprint, namespace ot-reltest-a-tiny, block rh-a-tiny
#   A-small    Scenario A, small footprint, namespace ot-reltest-a-small, block rh-a-small
#   B-<from>   Scenario B from an older source (B-v0.6.0), namespace ot-reltest-b-v060, block rh-b-<n>
#   C          Scenario C, lite, namespace ot-reltest-c, block rh-c
#   O          Scenario O, the offline package installed with no network, namespace ot-reltest-o, block rh-o
#   H          Scenario H, the Helm chart (k3d; binds no stock port)
# The B ids are derived from `test-upgrade.sh --list-sources`, which keeps its rule that fewer
# installable sources than required is not measured: no list, no B scenario ran.
#
# Each run writes `<id>.rc` (rc, HEAD, UTC) to RH_STATE_DIR; a file from another commit is read as
# not measured, never as a pass. A stock scenario also writes `<id>.field` (did it find the stock
# names and ports free). The serial run clears the directory first; a scheduler passes its own
# OT_REHEARSE_STATE_DIR per run.

RH_STATE_DIR="${OT_REHEARSE_STATE_DIR:-$REPO_ROOT/.release/${VERSION:-unknown}/rehearse}"
# shellcheck source=scripts/lib/port-blocks.sh
source "$REPO_ROOT/scripts/lib/port-blocks.sh"
# shellcheck source=scripts/release-tests/lib/scenario-names.sh
source "$REPO_ROOT/scripts/release-tests/lib/scenario-names.sh"
# shellcheck source=scripts/release-tests/lib/test-runs-dir.sh
source "$REPO_ROOT/scripts/release-tests/lib/test-runs-dir.sh"

rh_head() { git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown; }

# The Scenario B sources, newest first, as test-upgrade.sh derives them (cached for the run). The
# cache keeps each line as listed, `<tag>[<TAB><substitution note>]`; only the tag is printed, since
# it names the scenario (B-<tag>), its port block and FROM_VERSIONS (D-053: a note made B-v0.6.0
# find no block). test-upgrade.sh's REPORT.md and hops.tsv carry the notes.
# Two legs can list on the same scheduler tick: each writes its own temporary file and renames it
# into place, so neither can truncate the list the other is moving (pre-flight R4, 2026-12-21).
rh_upgrade_sources_raw() {
    local file="$RH_STATE_DIR/upgrade-sources" tmp
    if [[ ! -s "$file" ]]; then
        mkdir -p "$RH_STATE_DIR"
        tmp="$(mktemp "$file.XXXXXX")"
        ./scripts/release-tests/test-upgrade.sh --yes --list-sources 2>/dev/null | sed '/^$/d' >"$tmp" || : >"$tmp"
        mv -f "$tmp" "$file"
    fi
    cat "$file"
}
rh_upgrade_sources() { rh_upgrade_sources_raw | cut -f1; }

# Every scenario id of this release, in the serial order (the stock chain first, B-stock then A-std).
rh_scenario_ids() {
    local src first=1
    printf '%s\n' D
    while IFS= read -r src; do
        if ((first)); then
            printf 'B-stock\n'
            first=0
        fi
    done < <(rh_upgrade_sources | head -n 1)
    printf '%s\n' A-std A-tiny A-small
    rh_upgrade_sources | tail -n +2 | sed 's/^/B-/'
    printf '%s\n' C O H
}

# rh_scenario_ns ID -- the namespace a scenario runs in; empty for a stock one or one with no stack.
rh_scenario_ns() {
    case "$1" in
        A-tiny) echo ot-reltest-a-tiny ;;
        A-small) echo ot-reltest-a-small ;;
        C) echo ot-reltest-c ;;
        O) echo ot-reltest-o ;;
        B-stock) ;;
        B-*) printf 'ot-reltest-b-%s\n' "$(tr -cd 'a-z0-9' <<<"${1#B-}")" ;;
    esac
}

# rh_scenario_block ID -- the port block (scripts/lib/port-blocks.sh) of a namespaced scenario.
rh_scenario_block() {
    local n=0 src
    case "$1" in
        A-tiny) echo rh-a-tiny ;;
        A-small) echo rh-a-small ;;
        C) echo rh-c ;;
        O) echo rh-o ;;
        B-stock) ;;
        B-*)
            while IFS= read -r src; do
                n=$((n + 1))
                [[ "B-$src" == "$1" ]] && {
                    printf 'rh-b-%s\n' "$n"; return
                }
            done < <(rh_upgrade_sources | tail -n +2)
            ;;
    esac
}

rh_is_stock() { [[ "$1" == B-stock || "$1" == A-std ]]; }

# Running containers of the stock project (captured, never piped into `grep -q`: see 65-rehearse.sh).
# Stopped ones are not in the way: the scenario's own phase 00 removes those that would collide.
rh_stock_running() {
    docker ps --filter "label=com.docker.compose.project=${SC_STOCK_PROJECT}" --format '{{.Names}}' 2>/dev/null || true
}

rh_write_rc() {
    mkdir -p "$RH_STATE_DIR"
    printf '%s\t%s\t%s\n' "$2" "$(rh_head)" "$(date -u +%FT%TZ)" >"$RH_STATE_DIR/$1.rc"
}

# rh_read_rc ID -- this commit's recorded rc of a scenario; 3 (not measured) when none was recorded.
rh_read_rc() {
    local rc sha
    if [[ -f "$RH_STATE_DIR/$1.rc" ]] && IFS=$'\t' read -r rc sha _ <"$RH_STATE_DIR/$1.rc" &&
        [[ "$sha" == "$(rh_head)" && "$rc" =~ ^[0-9]+$ ]]; then
        echo "$rc"
    else
        echo 3
    fi
}

# rh_enter_namespace ID -- export the scenario's namespace and port block; 3 when it has no block.
rh_enter_namespace() {
    local ns block offset
    ns="$(rh_scenario_ns "$1")"
    [[ -n "$ns" ]] || return 0
    block="$(rh_scenario_block "$1")"
    if [[ -z "$block" ]] || ! offset="$(port_block_offset "$block" 2>/dev/null)"; then
        echo -e "${RED}${1}: no port block for namespace ${ns} (scripts/lib/port_blocks.py)${NC}" >&2
        return 3
    fi
    export OT_SCENARIO_NS="$ns"
    sc_export_port_block "$offset"
    echo -e "${BLUE}${1} runs in namespace ${ns}, port block ${block} (+${offset})${NC}" >&2
}

# A scenario with a GPU stack runs on TEST_GPU_DEVICE_ID only when that card is booked
# (scripts/lib/gpu_slots.py: GPU 0 needs a relay booking, GPU 2 must be listed): 3 when refused.
# A host whose GPUs cannot be read (exit 2) is left to the scenario's own GPU checks, which fail.
rh_gpu_allowed() {
    [[ "${TEST_USE_GPU:-true}" == "true" ]] || return 0
    local rc=0
    python3 "$REPO_ROOT/scripts/lib/gpu_slots.py" allowed "${TEST_GPU_DEVICE_ID:-1}" >&2 || rc=$?
    if ((rc == 3)); then
        echo -e "${RED}GPU ${TEST_GPU_DEVICE_ID:-1} is not booked for this run (OT_GPU_BOOKED)${NC}" >&2
        return 3
    fi
    ((rc == 0)) || echo -e "${YELLOW}could not read the GPUs (gpu_slots.py rc=${rc}); the scenario checks its card itself${NC}" >&2
    return 0
}

# The Scenario D cache A seeds from: the root D recorded for this image, when every D criterion passed.
rh_seed_from_d() {
    if cold_evidence_reusable; then
        export OT_COLD_CACHE_SEED="$COLD_CACHE_ROOT/cache"
        echo -e "${GREEN}seeding the model cache from Scenario D's run at ${COLD_CACHE_ROOT}${NC}" >&2
    fi
}

# The branch under test, prepared once before any install (A, B and C), in every mode. Exits 3 when
# it cannot be installed from where the scenarios fetch it.
rehearse_prepare_source() {
    # ---------------------------------------------------------------- branch under test
    #
    # ⚠️ INSIDE the non-waived branch on purpose. A `--patch` waiver runs no scenario and
    # therefore installs nothing, so demanding a pushed branch there would refuse a
    # rehearsal that was never going to download anything — which is exactly what it did
    # when this block sat above the `if` (3 tests in test_rehearse_patch_waiver.py).
    #
    # Scenarios A and C install through `setup-opentranscribe.sh`, which DOWNLOADS every
    # release-manifest.txt file (docker-compose.yml, deploy/compose/docker-compose.lite.yml,
    # opentranscribe.sh, ...) from $OPENTRANSCRIBE_BRANCH. Both scenario scripts default
    # TO_BRANCH to `master`, and this orchestrator used to leave that alone — so rehearsing an
    # unreleased version from a feature branch installed MASTER's deployment files, and every
    # compose or installer change in the release went unrehearsed. The stage that exists to
    # prove the release proved the previous one.
    #
    # Measured 2026-09-08: a /ml-models mount added for celery-cpu-worker, committed AND pushed,
    # was absent from the staged install tree (7 occurrences in the working tree, 4 on
    # origin/master, 2 staged) and `docker exec ...-celery-cpu-worker ls /ml-models` reported
    # "No such file or directory" after the fix. Worse, a standalone lite run passed 17/17 and
    # was credited to that fix; it had never been installed.
    #
    # ⚠️ This does NOT change where the INSTALLER script comes from, and must not. Root
    # CLAUDE.md's install-path section is explicit that setup-opentranscribe.sh legitimately
    # comes from the default branch while artifacts come from the resolved release ref -- a real
    # `curl | bash` user has exactly those two sources, which is why verify-install-paths.sh
    # exists. Only the manifest files were wrong.
    #
    # ⚠️ An unpushed branch REFUSES rather than falling back. The installer downloads, so a
    # branch the remote has never seen cannot be installed; quietly substituting master would
    # produce a green rehearsal for code that was never exercised -- the same defect wearing a
    # different hat.
    if [[ -z "${TO_BRANCH:-}" ]]; then
        TO_BRANCH="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")"
        if [[ -z "$TO_BRANCH" || "$TO_BRANCH" == "HEAD" ]]; then
            echo -e "${RED}✗ cannot determine the branch under test (detached HEAD?).${NC}" >&2
            echo -e "${RED}  Set TO_BRANCH=<branch> explicitly; rehearsing an unknown tree is${NC}" >&2
            echo -e "${RED}  worse than not rehearsing.${NC}" >&2
            exit 3
        fi
    fi
    # ⚠️ Only ask when there is something to ask. A tree with no `origin` (a tarball, or the
    # synthetic repo test_rehearse_patch_waiver.py builds) cannot be "accidentally rehearsing
    # master instead of the branch" -- that notion needs a remote to be meaningful -- and the
    # installer fails loudly by itself if the ref does not resolve. Refusing there would make
    # the stage unrunnable outside a clone while protecting against nothing. A real release
    # checkout always has origin, so the refusal below still fires where the hazard exists.
    #
    # RELEASE_REHEARSE_SOURCE=local (owner rule: no pushes until the release works): A and C
    # install the VERSION itself (OPENTRANSCRIBE_VERSION, a real `--version` user's path) from a
    # loopback https server holding `git archive HEAD`, with a release-artifacts.sums signed for
    # it, and the installer's signature check ON (no override). rehearse-local-source.sh proves
    # every served file equals HEAD and passes that check before any scenario runs. The default
    # `origin` is the real-release mode and keeps every check below.
    REHEARSE_SOURCE="${RELEASE_REHEARSE_SOURCE:-origin}"
    if [[ "$REHEARSE_SOURCE" == "local" ]]; then
        if ! rls_start "$VERSION"; then
            echo -e "${RED}✗ could not serve HEAD's deployment files locally (see above).${NC}" >&2
            exit 3
        fi
        echo -e "${BLUE}Rehearsing from the LOCAL commit $(git -C "$REPO_ROOT" rev-parse --short HEAD) via ${OPENTRANSCRIBE_RAW_BASE} (nothing pushed)${NC}" >&2
    elif [[ "$REHEARSE_SOURCE" != "origin" ]]; then
        echo -e "${RED}✗ RELEASE_REHEARSE_SOURCE must be origin or local, not '${REHEARSE_SOURCE}'.${NC}" >&2
        exit 2
    elif ! git -C "$REPO_ROOT" remote get-url origin >/dev/null 2>&1; then
        echo -e "${YELLOW}⚠ no 'origin' remote: cannot verify that '${TO_BRANCH}' is${NC}" >&2
        echo -e "${YELLOW}  pushed. The installer will fail loudly if it does not resolve.${NC}" >&2
    elif ! git -C "$REPO_ROOT" ls-remote --exit-code --heads origin "$TO_BRANCH" >/dev/null 2>&1; then
        echo -e "${RED}✗ branch '${TO_BRANCH}' is not on origin.${NC}" >&2
        echo -e "${RED}  Scenarios A and C install by DOWNLOADING the manifest files from it, so${NC}" >&2
        echo -e "${RED}  an unpushed branch cannot be rehearsed. Push it first:${NC}" >&2
        echo -e "${RED}      git push -u origin ${TO_BRANCH}${NC}" >&2
        exit 3
    elif ! rehearse_remote_matches_local "$TO_BRANCH"; then
        exit 3
    fi
    export TO_BRANCH
    if [[ "$REHEARSE_SOURCE" == "local" ]]; then
        echo -e "${BLUE}Rehearsing the install of ${OT_REHEARSE_INSTALL_VERSION} with its signed file list verified${NC}" >&2
    else
        # The branch under test has no signed release metadata (signing happens at `finish`), so the
        # installer's fail-closed signature check cannot pass for it. The override names exactly this
        # ref (a leftover value cannot cover another release), is used only by these scenarios, and is
        # not a documented end-user setting. The signed path is covered by
        # test_release_signing_verify.py, by the local source mode, and, after publishing, by finish's
        # signed-install-verified criterion.
        export OPENTRANSCRIBE_ALLOW_UNSIGNED="$TO_BRANCH"
        echo -e "${BLUE}Rehearsing the deployment files from branch: ${TO_BRANCH}${NC}" >&2
    fi
}

# rh_run_scenario ID -- run one scenario and tear its stack down; writes <id>.rc; returns its rc.
rh_run_scenario() {
    local id="$1" rc=0 ns teardown_rc=0
    ns="$(rh_scenario_ns "$id")"
    mkdir -p "$RH_STATE_DIR"
    rh_write_rc "$id" 3 # a run that dies before the end stays "not measured"
    if rh_is_stock "$id" && [[ -n "$(rh_stock_running)" ]]; then
        echo -e "${RED}${id}: the stock project still runs containers; the stock chain cannot run${NC}" >&2
        printf 'fail\tthe stock project still ran containers\n' >"$RH_STATE_DIR/$id.field"
        return 3
    fi
    rh_is_stock "$id" && printf 'pass\tstock names and ports free\n' >"$RH_STATE_DIR/$id.field"
    case "$id" in
        D)
            run_and_record_scenario_d || rc=$?
            ;;
        H)
            run_scenario_h_foreground || rc=$?
            ;;
        A-std | A-tiny | A-small)
            local fp=() footprint="${id#A-}"
            [[ "$id" == A-std ]] || fp=(--footprint "$footprint")
            rh_seed_from_d
            (
                rh_enter_namespace "$id" || exit $?
                [[ "$id" == A-tiny ]] && export TEST_USE_GPU=false
                rh_gpu_allowed || exit $?
                rehearse_timed "Scenario ${id}" ./scripts/release-tests/test-fresh-install.sh --yes ${fp[@]+"${fp[@]}"}
            ) || rc=$?
            # The run root (its REPORT.md and diagnostics), as test-fresh-install.sh recorded it.
            cp "$OT_TEST_RUNS_DIR/.last-${ns:-ot-reltest-fresh}" "$RH_STATE_DIR/$id.root" 2>/dev/null || true
            teardown_scenario "Scenario ${id}" "${ns:-$SC_STOCK_PROJECT}" env OT_SCENARIO_NS="$ns" ./scripts/release-tests/test-fresh-install.sh || teardown_rc=$?
            ;;
        B-*)
            local src
            if [[ "$id" == B-stock ]]; then
                src="$(rh_upgrade_sources | head -n 1)"
            else
                src="${id#B-}"
            fi
            if [[ -z "$src" ]]; then
                echo -e "${RED}${id}: test-upgrade.sh listed no source release${NC}" >&2
                rh_write_rc "$id" 3
                return 3
            fi
            (
                rh_enter_namespace "$id" || exit $?
                rh_gpu_allowed || exit $?
                export UPGRADE_VARIANT_VERDICT_FILE="$RH_STATE_DIR/upgrade-variants.tsv"
                FROM_VERSIONS="$src" REQUIRE_PREVIOUS=1 \
                    rehearse_timed "Scenario ${id}" ./scripts/release-tests/test-upgrade.sh --yes
            ) || rc=$?
            teardown_scenario "Scenario ${id}" "${ns:-$SC_STOCK_PROJECT}" env OT_SCENARIO_NS="$ns" FROM_VERSIONS="$src" ./scripts/release-tests/test-upgrade.sh || teardown_rc=$?
            ;;
        O)
            # The offline package is built from the model cache Scenario D left (or one the caller
            # names); nothing is downloaded. No cache is "not measured", never a pass. No GPU unless
            # OT_OFFLINE_USE_GPU=true (then the card must be booked). Teardown selects by the ot-reltest-o namespace, label and ownership stamp.
            local oi_gpu=()
            (
                rh_enter_namespace O || exit $?
                rh_seed_from_d
                export TEST_USE_GPU=false
                # The release's own images, never :latest (D-053): the package saves them, its compose
                # asks for them, and download-models.sh and the install helper run them.
                export OT_IMAGE_TAG="v${VERSION#v}"
                export OT_ENGINE_IMAGE="davidamacey/opentranscribe-engine:${OT_IMAGE_TAG}"
                export OFFLINE_MODEL_CACHE_SOURCE="${OFFLINE_MODEL_CACHE_SOURCE:-${OT_COLD_CACHE_SEED:-}}"
                if [[ -z "$OFFLINE_MODEL_CACHE_SOURCE" ]]; then
                    echo -e "${RED}O: no provisioned model cache (Scenario D left none and OFFLINE_MODEL_CACHE_SOURCE is unset)${NC}" >&2
                    exit 3
                fi
                if [[ "${OT_OFFLINE_USE_GPU:-false}" == "true" ]]; then
                    rh_gpu_allowed || exit $?
                    oi_gpu=(--gpu)
                fi
                rehearse_timed "Scenario O" ./scripts/release-tests/test-offline-install.sh --build --yes ${oi_gpu[@]+"${oi_gpu[@]}"}
            ) || rc=$?
            teardown_scenario "Scenario O" "$ns" env OT_SCENARIO_NS="$ns" OT_IMAGE_TAG="v${VERSION#v}" ./scripts/release-tests/test-offline-install.sh || teardown_rc=$?
            ;;
        C)
            (
                rh_enter_namespace C || exit $?
                export DEMO_LEG_VERDICT_FILE="$RH_STATE_DIR/demo-leg.tsv"
                : >"$DEMO_LEG_VERDICT_FILE"
                rehearse_timed "Scenario C" ./scripts/release-tests/test-lite-mode.sh --yes
            ) || rc=$?
            teardown_scenario "Scenario C" "$ns" env OT_SCENARIO_NS="$ns" ./scripts/release-tests/test-lite-mode.sh || teardown_rc=$?
            ;;
        *)
            echo -e "${RED}unknown scenario '${id}' (one of: $(rh_scenario_ids | paste -sd' ' -))${NC}" >&2
            return 2
            ;;
    esac
    rh_write_rc "$id" "$rc"
    # A stack that would not go away is a fact about the host, kept apart from the scenario's verdict:
    # the next rehearsal refuses until it is gone, so say how to remove it.
    if ((teardown_rc != 0)); then
        printf '%s\t%s\n' "$teardown_rc" "$(rh_head)" >"$RH_STATE_DIR/$id.teardown"
        echo -e "${YELLOW}${id}'s stack did not tear down cleanly (rc=${teardown_rc}); the next rehearsal refuses until it is gone:${NC}" >&2
        echo -e "${YELLOW}    OT_SCENARIO_NS=${ns} ./scripts/release-tests/<its test-*.sh> --cleanup --yes${NC}" >&2
    else
        rm -f "$RH_STATE_DIR/$id.teardown"
    fi
    return "$rc"
}

# The highest-precedence rc of the teardowns this commit recorded (4, then 3, then any other).
rh_teardown_rc() {
    local f rc sha worst=0
    for f in "$RH_STATE_DIR"/*.teardown; do
        [[ -f "$f" ]] || continue
        IFS=$'\t' read -r rc sha <"$f" || continue
        [[ "$sha" == "$(rh_head)" ]] || continue
        if ((rc == 4)); then
            worst=4
        elif ((rc == 3 && worst != 4)); then
            worst=3
        elif ((worst == 0)); then
            worst=$rc
        fi
    done
    echo "$worst"
}

# Every B hop's rc rolled up with test-upgrade.sh's own precedence 4 -> 2 -> 3 -> 1 -> 0.
rh_upgrade_rc() {
    local id rc agg=0 any=0
    while IFS= read -r id; do
        [[ "$id" == B-* ]] || continue
        any=1
        rc="$(rh_read_rc "$id")"
        case "$rc" in
            0) ;;
            4) agg=4 ;;
            2) ((agg != 4)) && agg=2 ;;
            3) ((agg != 4 && agg != 2)) && agg=3 ;;
            *) ((agg == 0)) && agg=1 ;;
        esac
    done < <(rh_scenario_ids)
    ((any)) || agg=3
    echo "$agg"
}

# stock-install-on-stock-ports: what the stock chain's A-std published while it was up
# (diagnostics/published.tsv, written before its teardown). Every container must be the stock
# project's, under a stock name, publishing only stock ports, the frontend on its stock port.
# Prints "<outcome><TAB><detail>".
rh_stock_install_outcome() {
    local root file name project ports port kv n=0 seen=" " frontend="${SC_PORT_VARS[0]#*=}"
    local -a bad=() stock=()
    for kv in "${SC_PORT_VARS[@]}"; do stock+=("${kv#*=}"); done
    [[ -s "$RH_STATE_DIR/A-std.root" ]] || {
        printf 'not-measured\tScenario A-std recorded no run root\n'; return
    }
    root="$(<"$RH_STATE_DIR/A-std.root")"
    file="$root/diagnostics/published.tsv"
    [[ -s "$file" ]] || {
        printf 'not-measured\tno %s (the stack never came up)\n' "$file"; return
    }
    while IFS=$'\t' read -r name project ports; do
        [[ -n "$name" ]] || continue
        n=$((n + 1))
        [[ "$project" == "$SC_STOCK_PROJECT" ]] || bad+=("${name} runs under project ${project}")
        [[ "$name" == "${SC_STOCK_PREFIX}-"* ]] || bad+=("${name} is not a stock name")
        for port in $(grep -oE ':[0-9]+->' <<<"$ports" | tr -d ':>-' | sort -u); do
            [[ " ${stock[*]} " == *" ${port} "* ]] || bad+=("${name} publishes ${port}")
            seen+="${port} "
        done
    done <"$file"
    [[ "$seen" == *" ${frontend} "* ]] || bad+=("nothing published the stock frontend port ${frontend}")
    if ((${#bad[@]})); then
        printf 'fail\t%s\n' "${bad[*]}"
    else
        printf 'pass\t%d containers of project %s on stock names, host ports%s\n' "$n" "$SC_STOCK_PROJECT" \
            "$(tr ' ' '\n' <<<"$seen" | sed '/^$/d' | sort -un | tr '\n' ' ' | sed 's/^/ /;s/ $//')"
    fi
}

# live-stack-stopped for a run recorded scenario by scenario: each stock scenario wrote whether it
# found the stock names and ports free. Prints "<outcome><TAB><detail>".
rh_field_outcome() {
    local f line seen=0
    for f in "$RH_STATE_DIR"/B-stock.field "$RH_STATE_DIR"/A-std.field; do
        [[ -f "$f" ]] || continue
        seen=1
        line="$(<"$f")"
        [[ "${line%%$'\t'*}" == pass ]] || {
            printf '%s\n' "$line"; return
        }
    done
    ((seen)) && printf 'pass\tthe stock chain found the stock names and ports free\n' ||
        printf 'not-measured\tno stock scenario ran\n'
}
