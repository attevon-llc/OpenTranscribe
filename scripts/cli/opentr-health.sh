#!/usr/bin/env bash
# opentr.sh health and healthcheck-all.
# Sourced by opentr.sh, never run on its own.

# Function to check health of all services
# Machine-checkable health gate.
#
# check_health() below is a human status dump: every probe ends in
# `|| echo "⚠️ ..."`, so it always exits 0 and can never gate anything. That is
# the right behaviour for someone eyeballing a stack, and the wrong behaviour for
# a release step or a CI job, which needs a non-zero exit.
#
# Rather than change check_health's semantics (and break anyone parsing it), this
# re-probes the same services and accumulates failures.
#
# Usage: ./opentr.sh healthcheck-all [--json]
healthcheck_all() {
    local as_json=false
    [ "${1:-}" = "--json" ] && as_json=true

    local failures=() results=()

    _probe() {
        local name="$1"; shift
        if "$@" >/dev/null 2>&1; then
            results+=("{\"service\":\"$name\",\"status\":\"ok\"}")
            $as_json || echo "  ✅ $name"
        else
            failures+=("$name")
            results+=("{\"service\":\"$name\",\"status\":\"fail\"}")
            $as_json || echo "  ❌ $name"
        fi
    }

    $as_json || echo "🩺 Health gate:"

    _probe backend docker compose exec -T backend python3 -I /app/scripts/http_probe.py http://localhost:8080/health
    _probe redis docker compose exec -T redis redis-cli ping
    _probe postgres docker compose exec -T postgres pg_isready -U postgres
    _probe opensearch docker compose exec -T opensearch curl -sf http://localhost:9200
    _probe minio docker compose exec -T minio curl -sf http://localhost:9000/minio/health/live

    # Readiness carries the schema check, which is what makes this useful after an
    # upgrade: a backend can answer /health while sitting on a stale schema.
    _probe backend-ready docker compose exec -T backend python3 -I /app/scripts/http_probe.py http://localhost:8080/health/ready

    if $as_json; then
        local joined
        joined=$(
            IFS=,
            echo "${results[*]}"
        )
        printf '{"stage":"healthcheck-all","status":"%s","checks":[%s]}\n' \
            "$([ ${#failures[@]} -eq 0 ] && echo pass || echo fail)" "$joined"
    fi

    if [ ${#failures[@]} -eq 0 ]; then
        $as_json || echo "✅ All services healthy."
        return 0
    fi
    $as_json || echo "❌ Unhealthy: ${failures[*]}"
    return 1
}

check_health() {
    echo "🩺 Checking health of all services..."

    # Check if services are running
    docker compose ps

    # Check specific service health if available
    echo "📋 Backend health:"
    docker compose exec -T backend python3 -I /app/scripts/http_probe.py --print-body http://localhost:8080/health || echo "⚠️ Backend health check failed."

    echo "📋 Redis health:"
    docker compose exec -T redis redis-cli ping || echo "⚠️ Redis health check failed."

    echo "📋 Postgres health:"
    docker compose exec -T postgres pg_isready -U postgres || echo "⚠️ Postgres health check failed."

    echo "📋 OpenSearch health:"
    docker compose exec -T opensearch curl -s http://localhost:9200 >/dev/null && echo "OK" || echo "⚠️ OpenSearch health check failed."

    echo "📋 MinIO health:"
    docker compose exec -T minio curl -s http://localhost:9000/minio/health/live >/dev/null && echo "OK" || echo "⚠️ MinIO health check failed."

    echo "📋 Flower health:"
    if docker compose exec -T flower python3 -I /app/scripts/http_probe.py "http://localhost:5555/${FLOWER_URL_PREFIX:-flower}/healthcheck" >/dev/null 2>&1; then
        echo "OK (http://localhost:${FLOWER_PORT:-5175}/${FLOWER_URL_PREFIX:-flower}/)"
    else
        # `grep -c` + a count test, never `grep -q` — see docker_runtime_has_nvidia's header
        # for why a `-q` reader silently inverts these pipelines under `set -o pipefail`.
        if [ "$(docker compose ps flower 2>/dev/null | grep -c "Up")" -gt 0 ]; then
            echo "⚠️ Flower container running but not responding"
        else
            echo "⚠️ Flower not running"
        fi
    fi

    # NGINX health (only if configured)
    if [ -n "$NGINX_SERVER_NAME" ]; then
        echo "📋 NGINX health:"
        if curl -s -k "https://localhost:${NGINX_HTTPS_PORT:-443}/health" >/dev/null 2>&1 ||
            curl -s "http://localhost:${NGINX_HTTP_PORT:-80}/health" >/dev/null 2>&1; then
            echo "OK (https://$NGINX_SERVER_NAME)"
        else
            # Check if container is running but not responding
            if [ "$(docker compose ps nginx 2>/dev/null | grep -c "Up")" -gt 0 ]; then
                echo "⚠️ NGINX running but not responding"
            else
                echo "⚠️ NGINX not running"
            fi
        fi
    fi

    echo "✅ Health check complete."
}
