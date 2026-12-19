#!/bin/bash
# Sourced by guardrails.sh. What a release-test run owns: the compose project it starts (a record
# per project that survives the run being killed) and the stock-named volumes it creates (the
# issue #408 stamp, at the end of this file).
#
# Rehearsal of 2026-12-10: a logout killed the rehearsal in Scenario B. Its interrupt teardown was
# itself cut short by the second signal of the logout (the containers were stopped, never removed),
# and by design it left the volumes behind. The next run's preflight then refused every scenario
# ("pre-existing stock volumes found"), and its cleanup refused too ("belong to a compose project
# this run did not record owning"). The only ownership record was the single host-wide
# `.owned-stock-resources` stamp; every preflight overwrites it and every cleanup deletes it, so the
# next run's first cleanup erased it. A person had to remove 20 containers and 11 volumes by hand.
#
# So each run now records the project it is about to start, in a file of its own outside TEST_ROOT,
# BEFORE the first `docker compose up`, and holds an flock on it for as long as it lives:
#
#   $GR_OWNERS_DIR/<project>.owner   project, run, scenario, label, test_root, pid, started,
#                                    and the project's volumes that existed before the claim
#   $GR_OWNERS_DIR/<project>.lock    flock held by the claiming process
#
# The kernel drops an flock when the process exits, SIGKILL included, so "the owner is gone" needs
# no pid check (no pid reuse hazard): the precedent is scripts/test/testrun-registry.sh.
#
# Who removes a recorded project:
#   - the run itself, from its EXIT check, when OT_RELEASE_TEST_TEARDOWN_ON_EXIT=1
#     (65-rehearse.sh sets it: in a rehearsal every exit, pass, fail or signal, tears down);
#     standalone runs leave the stack up for inspection, as their last line says;
#   - any later preflight or --cleanup, once the owner is no longer alive (gr_reap_abandoned_stacks).
# A project with no record, or whose owner is alive, is never touched. Only the stock project and
# the ot-reltest-* namespace can ever be torn down (gr_project_reapable); otfresh-* stacks, the dev
# stack and the homepage project cannot, whatever a record says.

GR_OWNERS_DIR="${GR_OWNERS_DIR:-$OT_TEST_RUNS_DIR/.stack-owners}"
GR_OWNED_PROJECT=""
GR_TRY_LOCK_FD=""

# gr_project_reapable PROJECT
#   0 when a release test may ever tear PROJECT down: the stock project its installer-driven
#   scenarios run under, or the ot-reltest-* namespace gr_check_project_name reserves. The deny
#   list is checked first so no GR_STOCK_PROJECT override can widen it.
gr_project_reapable() {
    local project="$1"
    case "$project" in
        "" | otfresh-* | transcribe-app | *homepage*) return 1 ;;
        ot-reltest-*) return 0 ;;
    esac
    [[ "$project" == "${GR_STOCK_PROJECT:-opentranscribe}" ]]
}

# One field of an ownership record ("" when absent).
gr_owner_field() {
    local value
    value="$(sed -n "s/^$2=//p" "$1" 2>/dev/null)" || value=""
    printf '%s' "${value%%$'\n'*}"
}

gr_owner_summary() {
    printf 'run=%s scenario=%s pid=%s started=%s test_root=%s' \
        "$(gr_owner_field "$1" run)" "$(gr_owner_field "$1" scenario)" "$(gr_owner_field "$1" pid)" \
        "$(gr_owner_field "$1" started)" "$(gr_owner_field "$1" test_root)"
}

# Take PROJECT's lock without waiting. 0 = taken (fd in GR_TRY_LOCK_FD; whoever held it is gone),
# 1 = a live process holds it, 2 = could not open or lock at all (treat as alive: fail closed).
gr_take_owner_lock() {
    GR_TRY_LOCK_FD=""
    command -v flock >/dev/null 2>&1 || return 2
    mkdir -p "$GR_OWNERS_DIR" 2>/dev/null || return 2
    exec {GR_TRY_LOCK_FD}>>"$GR_OWNERS_DIR/$1.lock" || {
        GR_TRY_LOCK_FD=""; return 2
    }
    if flock -n "$GR_TRY_LOCK_FD"; then
        return 0
    fi
    exec {GR_TRY_LOCK_FD}>&-
    GR_TRY_LOCK_FD=""
    return 1
}

gr_drop_owner_lock() {
    if [[ -n "${GR_TRY_LOCK_FD:-}" ]]; then
        exec {GR_TRY_LOCK_FD}>&-
    fi
    GR_TRY_LOCK_FD=""
}

# gr_claim_scenario_stack
#   Called by gr_preflight before anything starts a container. Takes the project's lock for the rest
#   of this process's life and writes its record. Dies when a LIVE run already owns the project:
#   two runs sharing one stack is how one run's teardown destroys the other's evidence.
gr_claim_scenario_stack() {
    local project="${GR_SCENARIO_PROJECT:?GR_SCENARIO_PROJECT unset}" record rc=0 vol
    gr_project_reapable "$project" ||
        gr_die "refusing to run a scenario under compose project '$project': a release test only runs under '${GR_STOCK_PROJECT:-opentranscribe}' or ot-reltest-*"
    record="$GR_OWNERS_DIR/$project.owner"
    gr_take_owner_lock "$project" || rc=$?
    if ((rc == 1)); then
        gr_die "compose project '$project' belongs to a release-test run that is still alive:
           $(gr_owner_summary "$record")
           Let it finish (or stop it); this run will not share its stack."
    elif ((rc != 0)); then
        gr_die "cannot record ownership of '$project' under $GR_OWNERS_DIR (flock from util-linux
           is required). Without the record a killed run's stack cannot be cleaned up safely."
    fi
    GR_TRY_LOCK_FD="" # the fd stays open, so the lock is held, until this process exits
    {
        echo "# Written by gr_claim_scenario_stack (lib/stack-ownership.sh) before the first 'up'."
        echo "# The process holding $project.lock owns the project; once nothing holds it, a later"
        echo "# preflight or --cleanup tears the project down. 'preexisting' volumes are never removed."
        echo "project=$project"
        echo "run=${OT_REHEARSAL_RUN_ID:-${TEST_SCENARIO:-unknown}-$$}"
        echo "scenario=${TEST_SCENARIO:-unknown}"
        echo "label=${TEST_LABEL:-}"
        echo "test_root=${TEST_ROOT:-}"
        echo "pid=$$"
        echo "started=$(date -u +%FT%TZ)"
        while IFS= read -r vol; do
            [[ -n "$vol" ]] && echo "preexisting=$vol"
        done < <(docker volume ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null || true)
    } >"$record.tmp.$$" && mv -f "$record.tmp.$$" "$record" ||
        gr_die "could not write the ownership record $record"
    GR_OWNED_PROJECT="$project"
    gr_ok "recorded ownership of compose project '$project' ($record)"
}

# gr_teardown_own_stack_on_exit — EXIT check registered by gr_preflight after the diagnostics capture.
gr_teardown_own_stack_on_exit() {
    [[ -n "$GR_OWNED_PROJECT" ]] || return 0
    if [[ "${OT_RELEASE_TEST_TEARDOWN_ON_EXIT:-0}" != "1" ]]; then
        gr_log "leaving compose project '$GR_OWNED_PROJECT' up; its ownership record lets --cleanup or the next run remove it"
        return 0
    fi
    gr_log "tearing down compose project '$GR_OWNED_PROJECT' (owned by this run) on exit"
    gr_teardown_owned_project "$GR_OWNED_PROJECT" || true
    return 0
}

# gr_teardown_owned_project PROJECT
#   Containers, then volumes, then networks of PROJECT, for a project whose record exists and whose
#   lock the caller holds. In the stock project only resources wearing the release-test label go (a
#   real install under that name wears none); ot-reltest-* is ours whole. A volume also must not be
#   on the record's preexisting list, must not carry the live-data marker (probed from inside a
#   container) and must have no holder left. The record is removed only when nothing is left.
#   Never fails the caller under `set -e`: returns 1 when something stayed.
gr_teardown_owned_project() {
    local project="$1" record="$GR_OWNERS_DIR/$1.owner" left=0 ids vols vol marker_rc holders tag net
    gr_project_reapable "$project" || {
        gr_warn "never tearing down compose project '$project'"; return 1
    }
    [[ -f "$record" ]] || {
        gr_warn "no ownership record for '$project'; not touching it"; return 1
    }
    local -a only_ours=(--filter "label=com.docker.compose.project=$project")
    [[ "$project" == ot-reltest-* ]] || only_ours+=(--filter "label=com.opentranscribe.release-test")

    ids="$(docker ps -aq "${only_ours[@]}" 2>/dev/null)" || ids=""
    if [[ -n "$ids" ]]; then
        gr_log "stopping and removing $(wc -l <<<"$ids") container(s) of '$project'"
        # stop, then rm: never `rm -f`, which is SIGKILL (a killed CUDA context has wedged this host's GPU).
        printf '%s\n' "$ids" | xargs -r docker stop >/dev/null 2>&1 || true
        printf '%s\n' "$ids" | xargs -r docker rm >/dev/null 2>&1 || true
    fi

    local -a preexisting=()
    local pre is_pre
    mapfile -t preexisting < <(sed -n 's/^preexisting=//p' "$record" 2>/dev/null || true)
    vols="$(docker volume ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null)" || vols=""
    for vol in $vols; do
        # A loop, not `printf | grep -q`: under pipefail an early-exiting grep can SIGPIPE the
        # producer and turn "pre-existing" into "ours to delete".
        is_pre=0
        for pre in ${preexisting[@]+"${preexisting[@]}"}; do
            [[ "$pre" == "$vol" ]] && {
                is_pre=1; break
            }
        done
        if ((is_pre)); then
            gr_log "leaving $vol alone: it existed before the run that owned '$project'"
            continue
        fi
        if [[ "$project" != ot-reltest-* ]]; then
            tag="$(docker volume inspect "$vol" --format '{{index .Labels "com.opentranscribe.release-test"}}' 2>/dev/null)" || tag=""
            if [[ -z "$tag" || "$tag" == "<no value>" ]]; then
                gr_warn "refusing to remove $vol: it carries no com.opentranscribe.release-test label"
                left=1
                continue
            fi
        fi
        if gr_volume_has_live_marker "$vol"; then marker_rc=0; else marker_rc=$?; fi
        if [[ $marker_rc -ne 1 ]]; then
            gr_warn "refusing to remove $vol: $(gr_live_marker_reason "$marker_rc")"
            left=1
            continue
        fi
        holders="$(gr_volume_holders "$vol")"
        if [[ -n "$holders" ]]; then
            gr_warn "refusing to remove $vol: still used by $holders"
            left=1
            continue
        fi
        if docker volume rm "$vol" >/dev/null 2>&1; then
            gr_ok "removed volume $vol"
        else
            gr_warn "could not remove volume $vol"
            left=1
        fi
    done

    while IFS= read -r net; do
        [[ -n "$net" ]] && { docker network rm "$net" >/dev/null 2>&1 || true; }
    done < <(docker network ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null || true)

    ids="$(docker ps -aq "${only_ours[@]}" 2>/dev/null)" || ids=""
    if [[ -n "$ids" ]]; then
        gr_warn "containers of '$project' did not go away: $(tr '\n' ' ' <<<"$ids")"
        left=1
    fi
    if ((left)); then
        gr_warn "compose project '$project' NOT fully removed; its record stays so a later run can retry"
        return 1
    fi
    rm -f -- "$record"
    gr_ok "compose project '$project' torn down; ownership record removed"
    return 0
}

# gr_reap_abandoned_stacks
#   Every recorded project whose owner is no longer alive: save its stack's evidence into the dead
#   run's TEST_ROOT (its own EXIT capture may never have finished), then tear it down. Called by
#   gr_preflight before the checks that refuse a leftover stack, by gr_cleanup, and by
#   reap-abandoned-stacks.sh (65-rehearse.sh's EXIT path). Returns 1 when something stayed.
gr_reap_abandoned_stacks() {
    [[ -d "$GR_OWNERS_DIR" ]] || return 0
    local record project rc status=0 root
    for record in "$GR_OWNERS_DIR"/*.owner; do
        [[ -f "$record" ]] || continue
        project="$(gr_owner_field "$record" project)"
        if [[ "$(basename "$record" .owner)" != "$project" ]] || ! gr_project_reapable "$project"; then
            gr_warn "ignoring ownership record $record: it names '$project', which a release test never tears down"
            continue
        fi
        [[ "$project" == "$GR_OWNED_PROJECT" ]] && continue
        rc=0
        gr_take_owner_lock "$project" || rc=$?
        if ((rc != 0)); then
            gr_log "compose project '$project' belongs to a live run; not touching it ($(gr_owner_summary "$record"))"
            continue
        fi
        gr_log "reaping compose project '$project', left by a run that is no longer alive ($(gr_owner_summary "$record"))"
        root="$(gr_owner_field "$record" test_root)"
        case "$root" in
            "$OT_TEST_RUNS_DIR"/* | /tmp/ot-reltest-*)
                if [[ -d "$root" ]] && mkdir -p "$root/at-reap" 2>/dev/null; then
                    (TEST_ROOT="$root/at-reap" GR_SCENARIO_PROJECT="$project" gr_capture_stack_diagnostics) || true
                fi
                ;;
        esac
        gr_teardown_owned_project "$project" || status=1
        gr_drop_owner_lock
    done
    return "$status"
}

# ─── Ownership stamp for stock-named resources (issue #408, part 2) ─────────
#
# Detecting a stale volume on the NEXT run is only half the fix; it still leaves
# the residue behind. Cleanup has to remove it — but the volume carries a
# production name, so "remove anything called opentranscribe_postgres_data" is
# precisely the rule that must never exist here.
#
# The invariant that makes this safe: gr_check_stale_stock_volumes has already
# run and either found NO stock volumes or removed them under an explicit
# opt-in. So at the moment preflight completes, every stock volume is absent,
# and any that exists afterwards was created BY THIS RUN. We record that fact
# while it is still true, rather than inferring it later from a name.
#
# The stamp lives outside TEST_ROOT because gr_cleanup deletes TEST_ROOT, and a
# standalone `--cleanup` invocation needs to read it after the fact.
# One stamp per namespace: namespaced scenarios run in parallel (lib/scenario-names.sh), and a
# shared file would let one run's stamp overwrite, or its cleanup remove, another's record.
GR_OWNED_STAMP="${GR_OWNED_STAMP:-$OT_TEST_RUNS_DIR/.owned-stock-resources${OT_SCENARIO_NS:+-$OT_SCENARIO_NS}}"

gr_stamp_owned_resources() {
    local proj="${GR_STOCK_PROJECT:-opentranscribe}"
    local dir
    dir="$(dirname "$GR_OWNED_STAMP")"
    mkdir -p "$dir" 2>/dev/null || {
        gr_warn "cannot write ownership stamp in $dir"; return 0
    }

    # Record the stock project's volumes that ALREADY EXIST, rather than a list
    # of names the test expects to create.
    #
    # A hand-maintained name list is the failure mode this whole harness exists
    # to avoid: GR_PROTECTED_VOLUMES covers the five data volumes, so
    # `pipeline_scratch` and `transcription-temp` were created by every run and
    # cleaned up by none — dangling residue that grows per release. Any volume
    # the stack gains in future would join them silently.
    #
    # Inverting it makes the rule self-maintaining: cleanup removes any
    # `${proj}_*` volume that was NOT here before the run. New volumes are
    # covered automatically; anything pre-existing is somebody else's and is
    # never touched.
    {
        echo "# Written by gr_stamp_owned_resources at preflight."
        echo "# 'preexisting' volumes belong to whatever was here BEFORE this run"
        echo "# and must never be removed. Any other ${proj}_* volume found at"
        echo "# cleanup time was created by this test and may be removed."
        echo "# Delete this file and cleanup will not touch stock-named resources."
        echo "scenario=${TEST_SCENARIO:-unknown}"
        echo "test_root=${TEST_ROOT:-unknown}"
        echo "project=${proj}"
        local vol
        while IFS= read -r vol; do
            [[ -n "$vol" ]] && echo "preexisting=$vol"
        done < <(docker volume ls -q 2>/dev/null | grep "^${proj}_" || true)
        echo "network=${proj}_default"
    } >"$GR_OWNED_STAMP"

    gr_ok "recorded test ownership of stock-named resources"
}

# Remove ONLY resources this run is recorded as owning. Three independent
# conditions must all hold for each removal, because the name alone proves
# nothing:
#   1. the ownership stamp lists it (verified absent at preflight),
#   2. it carries no .opentranscribe-live-data marker,
#   3. no container is currently using it.
gr_cleanup_owned_stock_resources() {
    if [[ ! -f "$GR_OWNED_STAMP" ]]; then
        gr_log "no ownership stamp — leaving stock-named resources untouched"
        return 0
    fi

    local vol net users proj="" line marker_rc
    local preexisting=()

    # Read the stamp ONCE, up front. It used to be opened twice — once here and
    # again for the recorded-resource pass below — and on the 2026-09-13 rehearsal
    # the second open failed with a bare
    # `.owned-stock-resources: No such file or directory` from bash itself, after
    # the first pass had already removed two volumes. That surfaced as "cleanup
    # reported a problem" with no indication of what the problem was. Whatever
    # unlinked it between the two opens (this function ends by rm -f'ing it), a
    # single read cannot be raced by it.
    local stamp_lines=()
    mapfile -t stamp_lines <"$GR_OWNED_STAMP"

    for line in ${stamp_lines[@]+"${stamp_lines[@]}"}; do
        case "$line" in
            project=*) proj="${line#project=}" ;;
            preexisting=*) preexisting+=("${line#preexisting=}") ;;
        esac
    done

    # Everything under the stock project that was not here before the run.
    if [[ -n "$proj" ]]; then
        local candidates=()
        while IFS= read -r vol; do
            [[ -n "$vol" ]] || continue
            local is_pre=0 p
            for p in ${preexisting[@]+"${preexisting[@]}"}; do
                [[ "$p" == "$vol" ]] && {
                    is_pre=1; break
                }
            done
            # The name prefix is not the project: `opentranscribe_homepage_data` starts with
            # `opentranscribe_` and belongs to the homepage project.
            local vproj
            vproj="$(docker volume inspect "$vol" \
                --format '{{index .Labels "com.docker.compose.project"}}' 2>/dev/null)" || vproj=""
            if ((is_pre)); then
                gr_log "leaving $vol alone — it existed before this run"
            elif [[ -n "$vproj" && "$vproj" != "<no value>" && "$vproj" != "$proj" ]]; then
                gr_log "leaving $vol alone — it belongs to compose project '$vproj'"
            else
                candidates+=("$vol")
            fi
        done < <(docker volume ls -q 2>/dev/null | grep "^${proj}_" || true)

        for vol in ${candidates[@]+"${candidates[@]}"}; do
            if gr_volume_has_live_marker "$vol"; then marker_rc=0; else marker_rc=$?; fi
            if [[ $marker_rc -ne 1 ]]; then
                gr_warn "refusing to remove $vol — $(gr_live_marker_reason "$marker_rc")"
                continue
            fi
            users=$(docker ps -a --filter "volume=$vol" --format '{{.Names}}' 2>/dev/null | tr '\n' ' ')
            if [[ -n "${users// /}" ]]; then
                gr_warn "refusing to remove $vol — still used by: ${users% }"
                continue
            fi
            if docker volume rm "$vol" >/dev/null 2>&1; then
                gr_ok "removed test-owned volume $vol"
            fi
        done
    fi

    for line in ${stamp_lines[@]+"${stamp_lines[@]}"}; do
        case "$line" in
            volume=*)
                vol="${line#volume=}"
                docker volume inspect "$vol" >/dev/null 2>&1 || continue

                if gr_volume_has_live_marker "$vol"; then marker_rc=0; else marker_rc=$?; fi
                if [[ $marker_rc -ne 1 ]]; then
                    gr_warn "refusing to remove $vol — $(gr_live_marker_reason "$marker_rc")"
                    continue
                fi

                users=$(docker ps -a --filter "volume=$vol" --format '{{.Names}}' 2>/dev/null | tr '\n' ' ')
                if [[ -n "${users// /}" ]]; then
                    gr_warn "refusing to remove $vol — still used by: ${users% }"
                    continue
                fi

                if docker volume rm "$vol" >/dev/null 2>&1; then
                    gr_ok "removed test-owned volume $vol"
                fi
                ;;
            network=*)
                net="${line#network=}"
                docker network inspect "$net" >/dev/null 2>&1 || continue
                users=$(docker network inspect "$net" --format '{{range .Containers}}{{.Name}} {{end}}' 2>/dev/null || echo "")
                if [[ -n "${users// /}" ]]; then
                    gr_warn "refusing to remove network $net — still has: ${users% }"
                    continue
                fi
                if docker network rm "$net" >/dev/null 2>&1; then
                    gr_ok "removed test-owned network $net"
                fi
                ;;
        esac
    done

    rm -f "$GR_OWNED_STAMP"
}
