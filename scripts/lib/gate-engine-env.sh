#!/bin/bash
#
# scripts/lib/gate-engine-env.sh — how a gate phase that talks to the stack reaches its engine.
# Sourced by run-integration-tests.sh; installs no trap.
#
# WHY: since v0.8.0 every text role (sentences, embeddings, rerank, PII, toxicity) and every
# job runs in the `ot-engine` service, and the app finds it through two variables the compose
# file sets on every backend and worker: OT_ENGINE_URL (a name on the compose network) and
# OT_ENGINE_INTERNAL_SECRET_FILE (the mounted secret). A gate phase runs on the HOST network
# (--network host, scripts/test/gate-container-python.sh) and the engine publishes no port, so
# neither variable existed there and `engine_registered()` was false: every test that goes
# through the engine failed "no engine is registered".
#
#   gate_engine_env   prints OT_ENGINE_URL=<engine container ip>:<port> and
#                     OT_ENGINE_INTERNAL_SECRET_FILE=<host path of the stack's secret file>,
#                     one per line. A bridge-network container address is routable from the
#                     host (the gate already reaches the stack's own containers that way).
#                     Only the PATH of the secret is handed on; the value is never read here
#                     (gate-container-python.sh mounts the file read-only at the same path).
#                     A variable the operator exported wins and is not printed. Prints a
#                     warning on stderr and nothing for what it cannot resolve: the tests that
#                     need the engine then fail with their own "no engine" message, never skip.
#                     Needs st_container (scripts/lib/stack-target.sh) and ST_PROJECT.

#: Where compose mounts the secret in every service (docker-compose.yml, secrets: block).
_GATE_ENGINE_SECRET_DEST=/run/secrets/ot_engine_internal_secret
#: The listener's port when no service of the stack states OT_ENGINE_URL.
_GATE_ENGINE_DEFAULT_PORT=8710

gate_engine_env() {
    local engine backend ip port url secret
    engine="$(st_container ot-engine)" || engine=""
    if [ -z "$engine" ]; then
        echo "⚠ no running ot-engine container; tests that need the engine will fail" >&2
        return 0
    fi

    if [ -z "${OT_ENGINE_URL:-}" ]; then
        ip="$(docker inspect "$engine" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' 2>/dev/null)" || ip=""
        ip="${ip%% *}"
        port="$_GATE_ENGINE_DEFAULT_PORT"
        # The URL the stack's own services use names the port; read it from the backend.
        if backend="$(st_container backend)" && [ -n "$backend" ]; then
            url="$(docker exec "$backend" printenv OT_ENGINE_URL 2>/dev/null)" || url=""
            url="${url%/}"
            [[ "$url" =~ :([0-9]+)$ ]] && port="${BASH_REMATCH[1]}"
        fi
        if [ -n "$ip" ]; then
            printf 'OT_ENGINE_URL=http://%s:%s\n' "$ip" "$port"
        else
            echo "⚠ could not read the engine's address; tests that need the engine will fail" >&2
        fi
    fi

    if [ -z "${OT_ENGINE_INTERNAL_SECRET_FILE:-}" ]; then
        secret="$(docker inspect "$engine" --format "{{range .Mounts}}{{if eq .Destination \"$_GATE_ENGINE_SECRET_DEST\"}}{{.Source}}{{end}}{{end}}" 2>/dev/null)" || secret=""
        if [ -n "$secret" ]; then
            printf 'OT_ENGINE_INTERNAL_SECRET_FILE=%s\n' "$secret"
        else
            echo "⚠ could not find the engine's secret file mount; tests that need the engine will fail" >&2
        fi
    fi
    return 0
}
