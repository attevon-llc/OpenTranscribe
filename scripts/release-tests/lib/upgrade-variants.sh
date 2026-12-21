#!/bin/bash
# Scenario B variants B-doc and B-legacy (plan 04, UPG-1; contract C5 and the release note text).
#
# The 0.6.x `update-full` cannot upgrade to 0.7.0 (it keeps running its own old code after it
# downloads the new files), so a 0.6.x user follows the release note. Both variants start from the
# FROM install the scenario staged and seeded (TEST_ROOT/before), on every named volume as phase 06c
# copied it with the FROM stack down (lib/volume-snapshot.sh), and run against the tree under test
# served locally by rehearse-local-source.sh (rls_start). A database dump alone is not enough: the TO
# release's OpenSearch has opened opensearch_data by then, and the FROM release's cannot open it.
# They run last (phase 17b), when the TO stack is up in TEST_ROOT/after:
#
#   B-doc, twice: the documented steps, with OT_IMAGE_TAG unset in .env, and with it pinned to the
#     source release until the user edits it to the new one (the release note's step 4).
#   B-legacy: the source release's OWN `update-full`, its curl sent to the local server by
#     lib/raw-mirror.sh. It must fail, and no data may be lost. The 0.7.0 `update-full` then runs
#     and must pass every B-doc assertion.
#
# The 0.7.0 manager and installer read OPENTRANSCRIBE_RAW_BASE, so only the old script needs the
# curl wrapper. The served list is signed by the rehearsal's throwaway key, and update-full takes no
# override for a signed release, so the manager the variants run is rls_start's OT_REHEARSE_MANAGER:
# the served (HEAD) opentranscribe.sh with only its keyring replaced, which rls_start proves. The
# 0.6.x install has no scripts/lib/release-verify.sh, so that run also proves the manager loads the
# release's verifier by its pin (test_manager_verifier_bootstrap.py is the unit half). Images are the locally
# built ones, so a generated overlay (OPENTRANSCRIBE_EXTRA_COMPOSE_FILES, the manager's test seam)
# pins pull_policy never and keeps the release-test label the destructive-step guardrails look for.
#
# `download-models` (release note step 6) is not run: the scenario's model cache is seeded, and a
# provisioning run is Scenario D's job.
#
# Each variant ends in one verdict line `<variant> TAB <FROM> TAB pass|fail TAB detail`, appended to
# $UPGRADE_VARIANT_VERDICT_FILE when 65-rehearse.sh set it; that file feeds the criteria
# upgrade-b-doc and upgrade-b-legacy.
#
# Sourced by test-upgrade.sh. Needs lib/{assertions,guardrails,api-client,update-commands,
# compose-patch,scenario-targeting,raw-mirror,contracts}.sh, _stage_manager_at (test-upgrade.sh), and
# TEST_ROOT, FROM_VERSION, LOCAL_IMAGE_TAG, TO_VERSION, TEST_LABEL, REPO_ROOT, TEST_BACKEND_PORT.

# shellcheck source=raw-mirror.sh
source "$(dirname "${BASH_SOURCE[0]}")/raw-mirror.sh"
# shellcheck source=contracts.sh
source "$(dirname "${BASH_SOURCE[0]}")/contracts.sh"
# shellcheck source=upgrade-layout.sh
source "$(dirname "${BASH_SOURCE[0]}")/upgrade-layout.sh"
# shellcheck source=volume-snapshot.sh
source "$(dirname "${BASH_SOURCE[0]}")/volume-snapshot.sh"
# shellcheck source=offline-db-read.sh
source "$(dirname "${BASH_SOURCE[0]}")/offline-db-read.sh"

# The scenario's own compose project (scenario-targeting.sh): a namespaced hop's namespace, else the
# installer's stock project. The variants judge the project and its volumes through this name.
UV_PROJECT="${UV_PROJECT:-${GR_SCENARIO_PROJECT:-opentranscribe}}"
UV_SOURCE_STARTED=0
# The image of the FROM postgres, recorded before B-legacy removes its container.
UV_PG_IMAGE=""
UV_VARIANTS="${UPGRADE_VARIANTS:-1}"

uv_ref() { printf '%s' "${OT_REHEARSE_INSTALL_VERSION:-v${TO_VERSION#v}}"; }

uv_stop_source() {
    ((UV_SOURCE_STARTED == 1)) || return 0
    rls_stop
}

# The local source (rls_start) is the rehearsal's own when 65-rehearse.sh started it; standalone, the
# variants start it. It refuses a dirty tree, so the verdict then names that reason.
uv_ensure_source() {
    if [[ -n "${OPENTRANSCRIBE_RAW_BASE:-}" && -n "${OT_REHEARSE_INSTALL_VERSION:-}" ]]; then
        return 0
    fi
    # shellcheck source=../../release/rehearse-local-source.sh
    source "$REPO_ROOT/scripts/release/rehearse-local-source.sh"
    rls_start "$TO_VERSION" || return 1
    UV_SOURCE_STARTED=1
    gr_register_exit_check uv_stop_source
}

uv_verdict() {
    local variant="$1" outcome="$2" detail="$3"
    [[ -n "${UPGRADE_VARIANT_VERDICT_FILE:-}" ]] || return 0
    printf '%s\t%s\t%s\t%s\n' "$variant" "$FROM_VERSION" "$outcome" "$detail" >>"$UPGRADE_VARIANT_VERDICT_FILE"
}

# uv_write_overlay FILE: pull_policy never and the release-test label on every service of the base
# file; in a namespaced hop also the namespace's container_name on each service that has one.
# update-full downloads the stock compose files (container_name: opentranscribe-*) and starts the
# stack in the same command, so the namespace sc_apply_namespace wrote into the installed files is
# gone before anything could write it again. This overlay rides on every compose call the manager
# makes (OPENTRANSCRIBE_EXTRA_COMPOSE_FILES), so it carries the names instead (D-050 F3).
# The services are read from base + prod, the pair every release chain starts with: the base file
# alone is not a valid project (its app services take their image from an overlay), and an overlay
# entry for a service the chain lacks would itself be invalid. Not interpolated, so no .env is read
# and a name built from COMPOSE_PROJECT_NAME stays the install's own. uv_overlay_uncovered checks
# the chain that actually ran.
uv_write_overlay() {
    local out="$1" config
    config="$(docker compose -p "$UV_PROJECT" -f "$REPO_ROOT/docker-compose.yml" \
        -f "$REPO_ROOT/deploy/compose/docker-compose.prod.yml" config --no-interpolate --format json)" || return 1
    printf '%s' "$config" | python3 -I -c '
import json, sys
key, value, ns, stock = sys.argv[1:5]
print("services:")
for name, svc in json.load(sys.stdin)["services"].items():
    print(f"  {name}:\n    pull_policy: never\n    labels:\n      {key}: \"{value}\"")
    cname = (svc or {}).get("container_name") or ""
    if ns and cname.startswith(f"{stock}-"):
        print(f"    container_name: {ns}{cname[len(stock):]}")
' "${TEST_LABEL%%=*}" "${TEST_LABEL#*=}" "${OT_SCENARIO_NS:-}" "${SC_STOCK_PREFIX:-opentranscribe}" >"$out"
}

# uv_stock_named_containers -> containers of a namespaced hop's project that carry a stock name.
uv_stock_named_containers() {
    [[ -n "${OT_SCENARIO_NS:-}" ]] || return 0
    docker ps -a --filter "label=com.docker.compose.project=${UV_PROJECT}" --format '{{.Names}}' 2>/dev/null |
        grep "^${SC_STOCK_PREFIX:-opentranscribe}-" || true
}

uv_media_rows() { rb_media_rows | sort; }
uv_volumes() {
    docker volume ls --filter "label=com.docker.compose.project=${UV_PROJECT}" --format '{{.Name}}' | sort
}

# The phase 06c record: `<volume> TAB <snapshot volume>` per named volume of the FROM install.
uv_snapshot_record() { printf '%s' "$TEST_ROOT/preupgrade-volumes.tsv"; }

# phase 06c: copy every named volume of the seeded FROM install, with its stack down, for the
# variants to start from. Stopped and started with the FROM release's own manager, so phase 08 still
# upgrades a running install as a user does. A failed copy is written down for the variants, which
# record it as FAIL rows; the upgrade itself goes on.
uv_phase_snapshot_volumes() {
    local stage="$TEST_ROOT/before" record err
    record="$(uv_snapshot_record)"
    err="${record%.tsv}.err"
    rm -f "$record" "$err"
    if [[ "$UV_VARIANTS" != "1" ]]; then
        gr_log "phase 06c: no volume copy, the B-doc and B-legacy variants are off"
        return 0
    fi
    gr_assert_not_repo_cwd "$stage"
    (cd "$stage" && ./opentranscribe.sh stop) || gr_die "'${FROM_VERSION} opentranscribe.sh stop' failed"
    if vs_snapshot "$UV_PROJECT" "$record"; then
        gr_ok "copied $(wc -l <"$record") named volume(s) of ${UV_PROJECT} for the upgrade variants"
    else
        printf '%s\n' "$(vs_error)" >"$err"
        rm -f "$record"
        gr_warn "phase 06c: the pre-upgrade volume copy failed, the variants will record it: $(vs_error)"
    fi
    (cd "$stage" && ./opentranscribe.sh start) || gr_die "'${FROM_VERSION} opentranscribe.sh start' failed after the volume copy"
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    ac_wait_for_health 900
}

# uv_reset_to_from NAME -- sets UV_DIR to TEST_ROOT/variant-NAME: the FROM install, its stack up on
# the volumes phase 06c copied. The running stack is stopped with the TO manager first. Never exits:
# a step that fails returns 1 with the reason in UV_RESET_ERR, so the variant records it and the run
# still reaches its summary (a gr_die here, inside a command substitution, used to end the hop).
uv_reset_to_from() {
    local name="$1" dir="$TEST_ROOT/variant-$1" pg manager_stage record err
    UV_DIR="" UV_RESET_ERR=""
    record="$(uv_snapshot_record)"
    err="${record%.tsv}.err"
    if [[ ! -s "$record" ]]; then
        UV_RESET_ERR="no pre-upgrade volume copy: $(cat "$err" 2>/dev/null || echo "phase 06c did not complete")"
        return 1
    fi
    pg="$(sc_container postgres)"
    [[ -z "$pg" ]] || gr_assert_target_is_test_database "$pg" opentranscribe "$TEST_ROOT/after/.env"
    manager_stage="$(_stage_manager_at "$TEST_ROOT/after")"
    gr_assert_not_repo_cwd "$manager_stage"
    if ! (cd "$manager_stage" && ./opentranscribe.sh stop) >&2; then
        UV_RESET_ERR="stopping the running stack with the ${TO_VERSION} manager failed"
        return 1
    fi
    if ! vs_restore "$UV_PROJECT" "$record"; then
        UV_RESET_ERR="putting back the pre-upgrade volumes failed: $(vs_error)"
        return 1
    fi
    rm -rf "$dir"
    cp -a "$TEST_ROOT/before" "$dir"
    gr_assert_not_repo_cwd "$dir"
    if ! (cd "$dir" && ./opentranscribe.sh start) >&2; then
        UV_RESET_ERR="${FROM_VERSION}'s own start failed on the pre-upgrade volumes"
        return 1
    fi
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    if ! (ac_wait_for_health 900) >&2; then
        UV_RESET_ERR="${FROM_VERSION}'s backend never became healthy on the pre-upgrade volumes"
        return 1
    fi
    UV_DIR="$dir"
}

# uv_pin_env DIR TAG|-: set OT_IMAGE_TAG in DIR/.env, or remove the line with "-" (the user's own edit).
uv_pin_env() {
    local env="$1/.env" tag="$2"
    sed -i '/^OT_IMAGE_TAG=/d' "$env"
    [[ "$tag" == "-" ]] || printf 'OT_IMAGE_TAG=%s\n' "$tag" >>"$env"
}

# uv_fetch_new_manager DIR: release note step 3, through the curl wrapper (the real raw URL).
uv_fetch_new_manager() {
    local dir="$1" shim="$1/.raw-mirror" ref
    ref="$(uv_ref)"
    OT_RAW_MIRROR_REF="$ref" rm_install_shim "$shim" || return 1
    cp "$dir/opentranscribe.sh" "$dir/opentranscribe.sh.0.6.bak"
    (
        cd "$dir" || exit 1
        OT_RAW_MIRROR_REF="$ref" rm_run_with_shim "$shim" curl -fsSL \
            "https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/${ref}/opentranscribe.sh" \
            -o opentranscribe.sh || exit 1
        chmod +x opentranscribe.sh
    ) || return 1
    uv_trust_rehearsal_key "$dir"
}

# uv_trust_rehearsal_key DIR: DIR's manager (HEAD's, as served) becomes rls_start's copy that differs
# only in trusting the rehearsal key (see the header).
uv_trust_rehearsal_key() {
    local dir="$1"
    [[ -f "${OT_REHEARSE_MANAGER:-}" ]] || {
        echo "OT_REHEARSE_MANAGER is not set: the local source (rls_start) did not run" >&2
        return 1
    }
    if ! git -C "$REPO_ROOT" show HEAD:opentranscribe.sh | cmp -s - "$dir/opentranscribe.sh"; then
        echo "${dir}/opentranscribe.sh is not the served HEAD manager" >&2
        return 1
    fi
    cp "$OT_REHEARSE_MANAGER" "$dir/opentranscribe.sh"
    chmod +x "$dir/opentranscribe.sh"
}

# uv_new_update_full LABEL DIR: the 0.7.0 manager's update-full, then restart, as the note says.
# With OT_IMAGE_TAG unset in .env it runs as a real user's does, with no ref given: the manager
# resolves the latest published release, which rls_start's API answer names as the served ref. A
# pinned .env names the local image tag, which the server does not serve, so that run is given the
# served ref.
uv_new_update_full() {
    local label="$1" dir="$2" overlay="$2/.variant-overlay.yml" rc=0 ref branch_env=()
    ref="$(uv_ref)"
    if [[ -n "$(python3 "$REPO_ROOT/scripts/lib/env_reader.py" "$dir/.env" OT_IMAGE_TAG)" ]]; then
        branch_env=("OPENTRANSCRIBE_BRANCH=$ref")
    fi
    if ! uv_write_overlay "$overlay"; then
        as_record FAIL "${label}: write the variant overlay" "docker compose config of the base file failed"
        return 0
    fi
    cp_stage_docs_context "$REPO_ROOT/docs-site" "$dir/docs-site"
    pushd "$dir" >/dev/null || gr_die "cannot enter ${dir}"
    env "${branch_env[@]}" OT_IMAGE_TAG="$LOCAL_IMAGE_TAG" \
        OPENTRANSCRIBE_EXTRA_COMPOSE_FILES="-f $overlay" ./opentranscribe.sh update-full </dev/null || rc=$?
    as_assert_eq "${label}: the 0.7.0 update-full exits 0" "0" "$rc"
    rc=0
    OT_IMAGE_TAG="$LOCAL_IMAGE_TAG" OPENTRANSCRIBE_EXTRA_COMPOSE_FILES="-f $overlay" \
        ./opentranscribe.sh restart </dev/null || rc=$?
    as_assert_eq "${label}: restart after update-full exits 0" "0" "$rc"
    popd >/dev/null || true
    # In a subshell: ac_wait_for_health exits on timeout, which would end the hop with no verdict.
    if (ac_wait_for_health 900) >&2; then
        as_record PASS "${label}: the backend is healthy after the upgrade"
    else
        as_record FAIL "${label}: the backend is healthy after the upgrade" "no /health within 900s"
    fi
}

# uv_chain_services DIR -> the services of the install's own chain, sorted; prints the reason and
#   returns 1 when the chain defines none.
uv_chain_services() {
    local dir="$1" chain services chain_args=()
    chain="$(uv_chain "$dir")"
    read -r -a chain_args <<<"$chain"
    services="$(cd "$dir" && docker compose "${chain_args[@]}" config --services 2>/dev/null | sort)" || services=""
    if [[ -z "$services" ]]; then
        echo "(the chain defines no service: ${chain:-no chain printed})"
        return 1
    fi
    printf '%s\n' "$services"
}

# uv_removed_services DIR -> containers of this project whose service the new chain no longer defines.
# `.Label`, not `index .Labels`: in `docker ps` .Labels is one comma-joined string, so the index form
# failed on every container and the check passed on no input at all.
uv_removed_services() {
    local services svc
    services="$(uv_chain_services "$1")" || {
        printf '%s\n' "$services"
        return 0
    }
    while IFS= read -r svc; do
        if [[ -n "$svc" ]] && ! grep -qx "$svc" <<<"$services"; then
            printf '%s\n' "$svc"
        fi
    done < <(docker ps -a --filter "label=com.docker.compose.project=${UV_PROJECT}" \
        --format '{{.Label "com.docker.compose.service"}}' | sort -u)
}

# uv_overlay_uncovered DIR -> services of the chain that ran which the variant overlay leaves without
# pull_policy never, the label and the namespace's name (an optional overlay can add a service).
uv_overlay_uncovered() {
    local services covered
    services="$(uv_chain_services "$1")" || {
        printf '%s\n' "$services"
        return 0
    }
    covered="$(sed -n 's/^  \([^ :]*\):$/\1/p' "$1/.variant-overlay.yml" 2>/dev/null | sort)" || covered=""
    comm -23 <(printf '%s\n' "$services") <(printf '%s\n' "$covered")
}

# uv_chain DIR -> the compose chain the install's manager would use (one line).
uv_chain() {
    (cd "$1" && ./opentranscribe.sh compose-files 2>/dev/null | tail -n 1) || true
}

# uv_assert_upgraded LABEL DIR VOLUMES_BEFORE MEDIA_BEFORE ENV_EXPECTED SOURCE_DIR
# The layout is judged against the tree under test's own manifest, never a fixed path (upgrade-layout.sh).
uv_assert_upgraded() {
    local label="$1" dir="$2" vols_before="$3" media_before="$4" env_expected="$5" source_dir="$6"
    local project manifest="$REPO_ROOT/release-manifest.txt"
    project="$(docker inspect "$(sc_container backend)" \
        --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || true)"
    as_assert_eq "${label}: project name unchanged" "$UV_PROJECT" "$project"
    as_assert_eq "${label}: every named volume is still there" "" \
        "$(comm -23 <(printf '%s\n' "$vols_before") <(uv_volumes))"
    as_assert_eq "${label}: media_file rows unchanged" "$media_before" "$(uv_media_rows)"
    if cmp -s "$dir/.env" "$env_expected"; then
        as_record PASS "${label}: .env is byte-identical to the user's own edit"
    else
        as_record FAIL "${label}: .env is byte-identical to the user's own edit" \
            "$(diff "$env_expected" "$dir/.env" | head -n 6 | tr '\n' ';')"
    fi
    as_assert_eq "${label}: every compose file the chain names is in the target manifest" "" \
        "$(uv_layout_chain_unlisted "$(uv_chain "$dir")" "$manifest")"
    as_assert_eq "${label}: no compose file at the root that the target manifest dropped" "" \
        "$(uv_layout_root_unlisted "$dir" "$manifest")"
    as_assert_eq "${label}: backups/layout-* holds every file the target manifest dropped" "" \
        "$(uv_layout_unbacked "$source_dir" "$dir" "$manifest")"
    as_assert_eq "${label}: no container of a removed service" "" "$(uv_removed_services "$dir")"
    as_assert_eq "${label}: the variant overlay covers every service of the chain" "" \
        "$(uv_overlay_uncovered "$dir" | tr '\n' ' ')"
    if [[ -n "${OT_SCENARIO_NS:-}" ]]; then
        as_assert_eq "${label}: every container keeps the ${OT_SCENARIO_NS} name" "" \
            "$(uv_stock_named_containers | tr '\n' ' ')"
    fi
    if ac_wait_for_engine_ready; then
        as_record PASS "${label}: the engine is ready"
    else
        as_record FAIL "${label}: the engine is ready"
    fi
    ct_assert_surfaces "$label" "$dir"
}

# B-legacy's first half: the old script's update-full must fail, and nothing may be lost.
uv_run_legacy_failure() {
    local label="$1" dir="$2" vols="$3" media="$4" rc=0 shim="$2/.raw-mirror" ref
    ref="$(uv_ref)"
    OT_RAW_MIRROR_REF="$ref" rm_install_shim "$shim" || return 1
    pushd "$dir" >/dev/null || gr_die "cannot enter ${dir}"
    OT_RAW_MIRROR_REF="$ref" rm_run_with_shim "$shim" ./opentranscribe.sh update-full </dev/null || rc=$?
    popd >/dev/null || true
    as_assert "${label}: the ${FROM_VERSION} update-full fails" '(( rc != 0 ))'
    as_assert_eq "${label}: volumes survive the failed update-full" "" \
        "$(comm -23 <(printf '%s\n' "$vols") <(uv_volumes))"
    # The 0.6.x update-full removes every container before it fails, so the rows are read from the
    # volume by a throwaway server of the image that last opened it (lib/offline-db-read.sh).
    if odr_media_rows "$UV_PROJECT" "$UV_PG_IMAGE"; then
        as_assert_eq "${label}: rows survive the failed update-full" "$media" "$(odr_rows | sort)"
    else
        as_record FAIL "${label}: rows survive the failed update-full" "$(odr_error)"
    fi
    if grep -q migrate_install_layout "$dir/opentranscribe.sh"; then
        as_record PASS "${label}: the failed run left the 0.7.0 manager on disk"
        uv_trust_rehearsal_key "$dir" || as_record FAIL "${label}: the manager left on disk is the served one"
    else
        as_record FAIL "${label}: the failed run left the 0.7.0 manager on disk" \
            "opentranscribe.sh is still the ${FROM_VERSION} script, so the release note's 'run update-full once more' has nothing to run"
        uv_fetch_new_manager "$dir" || true
    fi
}

# uv_run_variant NAME: one variant from a FROM install; its verdict is whether it added a FAIL.
uv_run_variant() {
    local name="$1" label dir fails_before="${as_fail:-0}" tag vols media rc=0
    case "$name" in
        doc-unset) label="B-doc (OT_IMAGE_TAG unset)" tag="-" ;;
        doc-pinned) label="B-doc (OT_IMAGE_TAG pinned, edited to the new release)" tag="$LOCAL_IMAGE_TAG" ;;
        legacy) label="B-legacy" tag="$LOCAL_IMAGE_TAG" ;;
        *) gr_die "unknown upgrade variant: $name" ;;
    esac
    gr_log "variant ${label}: ${FROM_VERSION} -> ${LOCAL_IMAGE_TAG}"
    if ! uv_reset_to_from "$name"; then
        as_record FAIL "${label}: start from the ${FROM_VERSION} install on its pre-upgrade volumes" "$UV_RESET_ERR"
        uv_verdict "$name" fail "${label}: ${UV_RESET_ERR}"
        return 0
    fi
    dir="$UV_DIR"
    vols="$(uv_volumes)"
    media="$(uv_media_rows)"
    UV_PG_IMAGE="$(docker inspect --format '{{.Image}}' "$(sc_container postgres)" 2>/dev/null)" || UV_PG_IMAGE=""
    pushd "$dir" >/dev/null || gr_die "cannot enter ${dir}"
    ./opentranscribe.sh backup || rc=$?
    as_assert_eq "${label}: backup with the ${FROM_VERSION} script exits 0" "0" "$rc"
    ./opentranscribe.sh stop || true
    popd >/dev/null || true
    uv_pin_env "$dir" "$tag"
    cp "$dir/.env" "$dir/.env.expected"
    if [[ "$name" == legacy ]]; then
        uv_run_legacy_failure "$label" "$dir" "$vols" "$media" || true
    else
        uv_fetch_new_manager "$dir" || as_record FAIL "${label}: fetch the new manager through the curl wrapper"
    fi
    uv_new_update_full "$label" "$dir"
    uv_assert_upgraded "$label" "$dir" "$vols" "$media" "$dir/.env.expected" "$TEST_ROOT/before"
    if ((${as_fail:-0} > fails_before)); then
        uv_verdict "$name" fail "$((${as_fail:-0} - fails_before)) assertion(s) failed, see the report rows labelled ${label}"
    else
        uv_verdict "$name" pass "${label} passed every assertion"
    fi
}

# phase 17b: all variants, or one explicit SKIP when the operator turned them off.
uv_phase_variants() {
    local name
    if [[ "$UV_VARIANTS" != "1" ]]; then
        as_record SKIP "B-doc and B-legacy upgrade variants" "UPGRADE_VARIANTS=0 / --no-variants"
        return 0
    fi
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    if ! uv_ensure_source; then
        as_record FAIL "B-doc and B-legacy upgrade variants" \
            "no local source of the tree under test (rls_start failed; a dirty tree is refused)"
        for name in doc-unset doc-pinned legacy; do uv_verdict "$name" fail "no local source"; done
        return 0
    fi
    for name in doc-unset doc-pinned legacy; do
        uv_run_variant "$name"
    done
}
