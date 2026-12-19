#!/bin/bash
# Sourced by guardrails.sh: the guards of a NAMESPACED release-test scenario (OT_SCENARIO_NS,
# lib/scenario-names.sh), which runs beside the stock chain and other namespaces. Defines
# functions only. Each acts on the scenario's own namespace and never on a stock-named resource
# (backend/tests/unit/tooling/test_rehearsal_namespace_guards.py).

# The namespaced half of gr_check_container_names: refuse when any container of the namespace's
# project, or holding one of its `<ns>-*` names, runs; warn about stopped ones (phase 00 removes
# them). Never reads the stock project.
gr_check_namespace_container_names() {
    local ns="$OT_SCENARIO_NS" running stopped
    running="$(printf '%s\n%s' \
        "$(docker ps --filter "label=com.docker.compose.project=${ns}" --format '{{.Names}}' 2>/dev/null || true)" \
        "$(gr_colliding_container_names "" || true)" | sed '/^$/d' | sort -u)"
    if [[ -n "$running" ]]; then
        gr_die "containers of namespace ${ns} are still running:
$running

They are a previous run of this namespaced scenario. Clear them with its own cleanup:

    OT_SCENARIO_NS=${ns} ./scripts/release-tests/test-<scenario>.sh --cleanup --yes"
    fi
    stopped="$(printf '%s\n%s' \
        "$(docker ps -a --filter "label=com.docker.compose.project=${ns}" --format '{{.Names}}' 2>/dev/null || true)" \
        "$(gr_colliding_container_names "-a" || true)" | sed '/^$/d' | sort -u)"
    if [[ -n "$stopped" ]]; then
        gr_warn "stopped ${ns}-* containers exist (will collide on create):"
        echo "$stopped" >&2
    fi
    gr_ok "no ${ns}-* containers running (namespaced: the stock project is not this scenario's)"
}

# gr_keep_own_project KIND -- filter container or volume ids on stdin to this scenario's own.
#   The release-test label is per SCENARIO (`release-test=fresh-install`), and A-standard, A-tiny
#   and A-small all wear it while running in parallel (plan 7.2). A namespaced scenario keeps only
#   its namespace's project; a stock one drops every OTHER `ot-reltest-*` project (another
#   scenario's namespace) and keeps its own projects and labelled resources with no project.
gr_keep_own_project() {
    local kind="$1" id project
    while IFS= read -r id; do
        [[ -n "$id" ]] || continue
        if [[ "$kind" == container ]]; then
            project="$(docker inspect "$id" --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null)" || project=""
        else
            project="$(docker volume inspect "$id" --format '{{index .Labels "com.docker.compose.project"}}' 2>/dev/null)" || project=""
        fi
        [[ "$project" == "<no value>" ]] && project=""
        if [[ -n "${OT_SCENARIO_NS:-}" ]]; then
            [[ "$project" == "$OT_SCENARIO_NS" ]] || continue
        elif [[ "$project" == ot-reltest-* && "$project" != "$TEST_PROJECT_NAME" ]]; then
            continue
        fi
        printf '%s\n' "$id"
    done
}
