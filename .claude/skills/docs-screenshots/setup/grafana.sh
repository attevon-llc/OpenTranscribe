#!/usr/bin/env bash
# Docs shots group "grafana": Grafana with data in its panels, signed in as the stack's admin.
# Shots: grafana-dashboards, grafana-backend-ops.
#
# Needs a capture stack started with the monitoring overlay:
#   ./opentr.sh start dev --fresh docs --with-monitoring
# Setup checks the Grafana and Prometheus containers, waits GRAFANA_WARMUP_SECONDS (default 300) so
# the panels have data, and writes a Playwright storage state (a Grafana session cookie) to
# .claude/tmp/docs-screenshots/<project>/grafana-state.json. The admin secret is GRAFANA_PASSWORD
# from the environment (the stack's generated one); it is read, never printed, never put on a command line.
# --undo removes the storage state.
# Usage: grafana.sh [--undo] [--dry-run]
GROUP=grafana
set -euo pipefail
# shellcheck source=_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

STATE_FILE="$STATE_DIR/grafana-state.json"
WARMUP=${GRAFANA_WARMUP_SECONDS:-300}

setup() {
    require_fresh_stack
    local svc
    for svc in grafana prometheus; do
        if [ "$DRY" = 1 ]; then
            echo "+ docker ps -q --filter label=com.docker.compose.project=$PROJECT --filter label=com.docker.compose.service=$svc (must exist: the stack needs --with-monitoring)"
        else
            [ -n "$(service_container "$svc")" ] || die "$PROJECT was not started with --with-monitoring ($svc missing)"
        fi
    done
    run mkdir -p "$STATE_DIR"
    run sleep "$WARMUP"
    if [ "$DRY" = 1 ]; then
        echo "+ POST http://127.0.0.1:<grafana port>/login as admin (GRAFANA_PASSWORD from the environment, not printed) and save the cookie jar as $STATE_FILE"
        return
    fi
    [ -n "${GRAFANA_PASSWORD:-}" ] || die "GRAFANA_PASSWORD is not set in the environment"
    local port
    port=$(docker port "$(service_container grafana)" 3000/tcp | head -n 1)
    python3 -c 'import json,os; print(json.dumps({"user": "admin", "password": os.environ["GRAFANA_PASSWORD"]}))' |
        curl -fsS --max-time 30 -c "$STATE_DIR/grafana.cookies" -H 'Content-Type: application/json' --data @- "http://127.0.0.1:${port##*:}/login" >/dev/null
    python3 - "$STATE_DIR/grafana.cookies" "$STATE_FILE" <<'PY'
import json, sys
cookies = []
for line in open(sys.argv[1]):
    line = line.removeprefix("#HttpOnly_").rstrip("\n")
    parts = line.split("\t")
    if len(parts) == 7 and not line.startswith("#"):
        domain, _, path, secure, expires, name, value = parts
        cookies.append({"name": name, "value": value, "domain": domain, "path": path,
                        "expires": int(expires) or -1, "httpOnly": True, "secure": secure == "TRUE",
                        "sameSite": "Lax"})
json.dump({"cookies": cookies, "origins": []}, open(sys.argv[2], "w"))
PY
    rm -f "$STATE_DIR/grafana.cookies"
    chmod 600 "$STATE_FILE"
}

undo() {
    run rm -f "$STATE_FILE" "$STATE_DIR/grafana.cookies"
}

main
