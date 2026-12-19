#!/bin/bash
# Which resources a release-test scenario owns: its compose project, its container-name prefix,
# its host ports and its running containers. Sourced by scenario-targeting.sh (so by guardrails.sh
# and every scenario); defines functions and the namespace constants only.
#
# Two shapes (docs-site/docs/developer-guide/release-rehearsals.md, "Namespaced scenarios"):
#   stock       OT_SCENARIO_NS unset. The installer's own project `opentranscribe` (lite: its own
#               `ot-reltest-lite` project), its stock `opentranscribe-<svc>` container names and
#               ports 5173-5183. The one stock chain (B newest hop, then A standard) runs like this,
#               because "a stock install on stock ports with stock names" is what it proves.
#   namespaced  OT_SCENARIO_NS=ot-reltest-<name>. The namespace is the compose project AND the
#               container-name prefix (the installed compose files are patched by
#               cp_apply_name_patch), the ports are the scenario's port block (FRONTEND_PORT ...,
#               exported by the caller) and volumes follow the project (`<ns>_postgres_data`).
#               Such a scenario never creates, inspects or removes a stock-named resource.
#
# A container is always found through its compose project and service LABELS (sc_container),
# never by a guessed `opentranscribe-<svc>` name: that name belongs to whichever stack holds it.
# backend/tests/unit/tooling/test_rehearsal_scenario_names.py fails on a literal container name
# anywhere in scripts/release-tests outside this file and the stock-only guards.

#: The installer's compose project and container-name prefix (docker-compose.yml `container_name:`).
export SC_STOCK_PROJECT=opentranscribe
SC_STOCK_PREFIX=opentranscribe

#: Every host port a scenario's compose files publish, with its stock value: docker-compose.yml,
#: deploy/compose/docker-compose.prod.yml and the lite scenario's mock overlays. A namespaced
#: scenario moves ALL of them by its block's offset; one left at its stock value would collide with
#: the stock chain running beside it. test_rehearsal_scenario_names.py derives the published set
#: from those compose files and fails when this list misses one.
SC_PORT_VARS=(
    FRONTEND_PORT=5173
    BACKEND_PORT=5174
    FLOWER_PORT=5175
    POSTGRES_PORT=5176
    REDIS_PORT=5177
    MINIO_PORT=5178
    MINIO_CONSOLE_PORT=5179
    OPENSEARCH_PORT=5180
    OPENSEARCH_ADMIN_PORT=5181
    DOCS_PORT=5183
    MOCK_ASR_PORT=5198
    MOCK_LLM_PORT=5199
)

# 0 when this scenario runs in a namespace.
sc_namespaced() { [[ -n "${OT_SCENARIO_NS:-}" ]]; }

# sc_check_namespace -- 0 for an unset namespace or a valid one; 2 (with the reason) otherwise.
#   A namespace is a compose project name the release-test reaper may remove
#   (lib/stack-ownership.sh gr_project_reapable allows only `ot-reltest-*`), so nothing else is one.
sc_check_namespace() {
    sc_namespaced || return 0
    if [[ ! "$OT_SCENARIO_NS" =~ ^ot-reltest-[a-z0-9][a-z0-9-]*$ ]]; then
        echo "OT_SCENARIO_NS='$OT_SCENARIO_NS' is not a release-test namespace (want ot-reltest-<a-z0-9->)" >&2
        return 2
    fi
    if [[ "$OT_SCENARIO_NS" == "ot-reltest-lite" ]]; then
        echo "OT_SCENARIO_NS=ot-reltest-lite is Scenario C's stock-name project; pick another namespace" >&2
        return 2
    fi
}

# sc_name_prefix -- the prefix of this scenario's container names.
sc_name_prefix() { printf '%s\n' "${OT_SCENARIO_NS:-$SC_STOCK_PREFIX}"; }

# sc_container SERVICE -- the running container of SERVICE in the scenario's own compose project
#   (GR_SCENARIO_PROJECT, set by scenario-targeting.sh), by label. Prints "" when none runs.
sc_container() {
    local out rc=0
    out="$(python3 "${REPO_ROOT:?}/scripts/lib/stack_target.py" container "${1:?service}" \
        --project "${GR_SCENARIO_PROJECT:?GR_SCENARIO_PROJECT unset}" --no-banner 2>/dev/null)" || rc=$?
    ((rc == 0)) && printf '%s\n' "$out"
    return 0
}

# sc_export_port_block OFFSET -- export every SC_PORT_VARS variable at its stock value + OFFSET.
#   The scenario scripts read FRONTEND_PORT ... into their TEST_*_PORT (and TEST_PORTS) values.
sc_export_port_block() {
    local offset="${1:?sc_export_port_block OFFSET}" kv
    [[ "$offset" =~ ^[0-9]+$ ]] || {
        echo "port offset '$offset' is not a number" >&2; return 2
    }
    for kv in "${SC_PORT_VARS[@]}"; do
        export "${kv%%=*}=$((${kv#*=} + offset))"
    done
}

# sc_ports -- this scenario's host ports, one line each (the exported values, else stock).
sc_ports() {
    local kv var
    for kv in "${SC_PORT_VARS[@]}"; do
        var="${kv%%=*}"
        printf '%s\n' "${!var:-${kv#*=}}"
    done
}

# sc_env_set FILE KEY VALUE -- replace KEY's line in a dotenv file, or append it.
sc_env_set() {
    local file="$1" key="$2" value="$3"
    if grep -q "^${key}=" "$file" 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$file"
    else
        printf '%s=%s\n' "$key" "$value" >>"$file"
    fi
}

# sc_apply_namespace DEPLOY_DIR -- make an installed deployment run in this scenario's namespace.
#   No-op for a stock scenario. Rewrites every literal stock `container_name:` of every compose file
#   under DEPLOY_DIR to the namespace (cp_apply_name_patch) and writes COMPOSE_PROJECT_NAME and the
#   port block into DEPLOY_DIR/.env, which opentranscribe.sh and compose both read. Called after the
#   installer wrote its files and before anything starts; for an upgrade, again after the swap.
sc_apply_namespace() {
    local dir="${1:?sc_apply_namespace DEPLOY_DIR}" file kv var
    sc_namespaced || return 0
    sc_check_namespace || return 2
    while IFS= read -r file; do
        cp_apply_name_patch "$file" "$OT_SCENARIO_NS"
    done < <(find "$dir" -maxdepth 4 -name '*.yml' -path '*compose*' -type f 2>/dev/null | sort)
    touch "$dir/.env"
    sc_env_set "$dir/.env" COMPOSE_PROJECT_NAME "$OT_SCENARIO_NS"
    for kv in "${SC_PORT_VARS[@]}"; do
        var="${kv%%=*}"
        sc_env_set "$dir/.env" "$var" "${!var:-${kv#*=}}"
    done
}
