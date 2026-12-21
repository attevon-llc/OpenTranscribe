#!/bin/bash
# refuse_on_host_churn <project> -> exit 4 (NOT MEASURED) while OTHER projects start containers.
#
# Chromium aborts in-flight requests on any host network change (net::ERR_NETWORK_CHANGED), and
# every container start or stop adds or removes a veth. Another project restarting containers
# every minute failed 1-4 random page boots per run (A16, 2026-12-02), and a project restarting
# 23 containers mid-run broke the wave-5 auth e2e LDAP/Keycloak phase (2026-12-05). Every browser
# runner calls this before its first browser phase. E2E_ALLOW_HOST_CHURN=<reason> overrides.
# Needs PROJECT_ROOT. Docker that cannot be asked (host_churn.py exit 2) refuses too.
# The cause is checked first (host_churn.py --cause-check): when the udev rule that keeps IPv6 off new
# host veths is active, churn cannot reach the browser and the guard passes, saying why. Measured
# 2026-12-19 (M-2): two smoke runs under a container start/stop every 10 s, zero
# ERR_NETWORK_CHANGED with the rule active. Without the rule it refuses exactly as before.
# The rule covers veths only: a network another project created in the window refuses either way,
# because a new bridge's IPv4 gateway address reaches Chromium too (D-069).
# OT_HOST_CHURN_CAUSE_CHECK=0 restores the symptom-only check.

refuse_on_host_churn() {
    local project="$1" churn churn_rc=0 cause=()
    if [[ -n "${E2E_ALLOW_HOST_CHURN:-}" ]]; then
        echo "E2E_ALLOW_HOST_CHURN set (${E2E_ALLOW_HOST_CHURN}): host churn check skipped" >&2
        return 0
    fi
    [[ "${OT_HOST_CHURN_CAUSE_CHECK:-1}" == "1" ]] && cause=(--cause-check)
    churn="$(python3 "$PROJECT_ROOT/scripts/lib/host_churn.py" --exclude-project "$project" ${cause[@]+"${cause[@]}"})" ||
        churn_rc=$?
    if [[ "$churn_rc" -ne 0 ]]; then
        echo "host churn: other projects started containers or created networks in the last 2 min," \
            "which breaks browser page loads (net::ERR_NETWORK_CHANGED):" >&2
        echo "${churn:-could not read docker events}" | sed 's/^/  /' >&2
        echo "  stop them, or set E2E_ALLOW_HOST_CHURN=<reason> to run anyway" >&2
        exit 4
    fi
}
