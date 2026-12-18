#!/bin/bash

# OpenTranscribe Utility Script
# A comprehensive script for all OpenTranscribe operations
# Usage: ./opentr.sh [command] [options]

# Fail on unset variables and on pipeline errors. NOTE: deliberately NO `set -e`
# — the script has many `|| true` / best-effort paths that rely on continuing
# after a non-zero exit.
set -uo pipefail

# Source common functions
# shellcheck source=scripts/lib/common.sh
source ./scripts/lib/common.sh
# shellcheck source=scripts/cli/opentr-targets.sh
source ./scripts/cli/opentr-targets.sh
# shellcheck source=scripts/cli/opentr-info.sh
source ./scripts/cli/opentr-info.sh
# shellcheck source=scripts/lib/ldap-test-overlay.sh
source ./scripts/lib/ldap-test-overlay.sh
# shellcheck source=scripts/lib/fresh-prod.sh
source ./scripts/lib/fresh-prod.sh
# shellcheck source=scripts/lib/embeddings-overlay.sh
source ./scripts/lib/embeddings-overlay.sh
# shellcheck source=scripts/lib/lite-demo-overlay.sh
source ./scripts/lib/lite-demo-overlay.sh
# shellcheck source=scripts/lib/model-cache-dir.sh
source ./scripts/lib/model-cache-dir.sh
# shellcheck source=scripts/lib/restart-services.sh
source ./scripts/lib/restart-services.sh
# shellcheck source=scripts/lib/gpu-device.sh
source ./scripts/lib/gpu-device.sh
# shellcheck source=scripts/lib/bench-stack.sh
source ./scripts/lib/bench-stack.sh
# shellcheck source=scripts/lib/bench-parity.sh
source ./scripts/lib/bench-parity.sh
# shellcheck source=scripts/lib/bench-rag.sh
source ./scripts/lib/bench-rag.sh
# shellcheck source=scripts/lib/engine-overlay.sh
source ./scripts/lib/engine-overlay.sh
# shellcheck source=scripts/lib/engine-scale.sh
source ./scripts/lib/engine-scale.sh
# shellcheck source=scripts/lib/prod-images.sh
source ./scripts/lib/prod-images.sh
# shellcheck source=scripts/lib/image-source.sh
source ./scripts/lib/image-source.sh
# shellcheck source=scripts/lib/fresh-images.sh
source ./scripts/lib/fresh-images.sh
# shellcheck source=scripts/cli/opentr-env.sh
source ./scripts/cli/opentr-env.sh
# shellcheck source=scripts/cli/opentr-help.sh
source ./scripts/cli/opentr-help.sh
# shellcheck source=scripts/cli/opentr-hardware.sh
source ./scripts/cli/opentr-hardware.sh
# shellcheck source=scripts/cli/opentr-overlays.sh
source ./scripts/cli/opentr-overlays.sh
# shellcheck source=scripts/cli/opentr-fresh.sh
source ./scripts/cli/opentr-fresh.sh
# shellcheck source=scripts/cli/opentr-stack-guard.sh
source ./scripts/cli/opentr-stack-guard.sh
# shellcheck source=scripts/cli/opentr-fresh-ops.sh
source ./scripts/cli/opentr-fresh-ops.sh
# shellcheck source=scripts/cli/opentr-options.sh
source ./scripts/cli/opentr-options.sh
# shellcheck source=scripts/cli/opentr-start.sh
source ./scripts/cli/opentr-start.sh
# shellcheck source=scripts/cli/opentr-reset.sh
source ./scripts/cli/opentr-reset.sh
# shellcheck source=scripts/cli/opentr-lifecycle.sh
source ./scripts/cli/opentr-lifecycle.sh
# shellcheck source=scripts/cli/opentr-bench.sh
source ./scripts/cli/opentr-bench.sh
# shellcheck source=scripts/cli/opentr-health.sh
source ./scripts/cli/opentr-health.sh
# shellcheck source=scripts/lib/footprint.sh
source ./scripts/lib/footprint.sh
# shellcheck source=scripts/lib/doctor.sh
source ./scripts/lib/doctor.sh
# shellcheck source=scripts/cli/footprint.sh
source ./scripts/cli/footprint.sh
# shellcheck source=scripts/cli/doctor.sh
source ./scripts/cli/doctor.sh
# shellcheck source=scripts/cli/opentr-dispatch.sh
source ./scripts/cli/opentr-dispatch.sh

# The fresh-stack port tables stay in this file, not in scripts/cli/opentr-fresh.sh: two tools
# read them from opentr.sh's text (scripts/release/fresh-stack-lib.sh and
# scripts/test/e2e/update-visual-baselines.sh).

# Every host port a fresh dev stack publishes, as "VAR=default" pairs. VAR is the
# variable the base compose files already interpolate into their single `ports:`
# entry; default is the value baked into that entry.
#
# --port-offset works by EXPORTING these variables (value + offset) so compose
# substitutes the moved port into the existing mapping. It must never emit a
# second `ports:` list in an overlay: compose APPENDS port lists when merging
# files, so an overlay-based offset republished the offset port *in addition to*
# the base one and collided with the main stack anyway (issue #343). The env-var
# route also preserves the `127.0.0.1:` loopback binding the base file puts on
# every infra port — an overlay list replaced that with a 0.0.0.0 bind.
#
# Source of truth: `ports:` entries in docker-compose.yml + deploy/compose/dev/docker-compose.dev.yml.
FRESH_PORT_VARS=(
    "FRONTEND_PORT=5173"         # frontend (dev override) → :5173
    "BACKEND_PORT=5174"          # backend                 → :8080
    "FLOWER_PORT=5175"           # flower                  → :5555
    "POSTGRES_PORT=5176"         # postgres                → :5432
    "REDIS_PORT=5177"            # redis                   → :6379
    "MINIO_PORT=5178"            # minio API               → :9000
    "MINIO_CONSOLE_PORT=5179"    # minio console           → :9001
    "OPENSEARCH_PORT=5180"       # opensearch API          → :9200
    "OPENSEARCH_ADMIN_PORT=5181" # opensearch admin        → :9600
    "DOCS_PORT=5183"             # docs (dev override)     → :8080
)

# Aux-overlay host ports, appended to the list above only when the matching
# --with-* flag is passed. Same contract: the overlay interpolates the variable
# into its single `ports:` entry, so exporting it moves the port (issue #347).
#
# LDAP_TEST_PORT / LDAP_TEST_UI_PORT are deliberately NOT named LDAP_PORT:
# LDAP_PORT is the backend's LDAP *client* port (`.env` ships LDAP_PORT=636), and
# offsetting that would silently repoint the app's LDAP config.
FRESH_KEYCLOAK_PORT_VARS=(
    "KEYCLOAK_PORT=8180" # keycloak → :8080
    "STEP_CA_PORT=9000"  # step-ca  → :9000
)
FRESH_AUTHENTIK_PORT_VARS=(
    "AUTHENTIK_PORT=9022" # authentik-server → :9000
)

# Port variables belonging to services that are PROFILE-GATED in their compose file and
# that no `opentr.sh` flag activates. They stay in the FRESH_*_PORT_VARS arrays above --
# `--port-offset` must renumber them, or an operator who does run the profile on a
# `--fresh` stack silently binds the main stack's port (issue #347) -- but the start-time
# port preflight must SKIP them, because nothing is going to bind them.
#
# ⚠️ The two consumers ask different questions, and conflating them cost a dev-gate run.
# `step-ca` is `profiles: ["pki"]` in deploy/compose/dev/docker-compose.keycloak.yml, so `--with-keycloak-test`
# starts Keycloak alone; the preflight nevertheless checked STEP_CA_PORT, whose default
# 9000 is one of the most contended ports on a developer machine (MinIO, Portainer, and on
# this host an unrelated container). The whole run was refused over a port belonging to a
# container that was never going to start.
#
# Deleting the entry from FRESH_KEYCLOAK_PORT_VARS would "fix" this by breaking isolation.
OT_PROFILE_GATED_PORT_VARS=(
    "STEP_CA_PORT" # step-ca, profiles: ["pki"] in deploy/compose/dev/docker-compose.keycloak.yml
)

FRESH_LDAP_PORT_VARS=(
    "LDAP_TEST_PORT=3890"       # lldap LDAP   → :3890
    "LDAP_TEST_LDAPS_PORT=6360" # lldap LDAPS  → :6360
    "LDAP_TEST_UI_PORT=17170"   # lldap web UI → :17170
)
FRESH_MOCK_LLM_PORT_VARS=(
    "MOCK_LLM_PORT=5199" # mock LLM provider → :5199
)
FRESH_MOCK_ASR_PORT_VARS=(
    "MOCK_ASR_PORT=5198" # mock cloud ASR provider → :5198
)
FRESH_SMB_PORT_VARS=(
    "SMB_TEST_PORT=4450" # samba → :445
)
FRESH_MONITORING_PORT_VARS=(
    "GRAFANA_PORT=5185"      # grafana    → :3000
    "PROMETHEUS_PORT=5186"   # prometheus → :9090
    "ALERTMANAGER_PORT=5188" # alertmanager → :9093
)
FRESH_LLM_TEST_PORT_VARS=(
    "LLM_TEST_PORT=5195"        # vLLM   → :8000
    "LLM_TEST_OLLAMA_PORT=5196" # ollama → :11434
)
# deploy/compose/dev/docker-compose.pki-dev.yml publishes BOTH — declares no container_name (backend
# and frontend are already re-pinned by FRESH_NAMED_SERVICES), but DOES publish
# ports, so the --with-pki exemption in
# backend/tests/unit/tooling/test_opentr_fresh_aux_isolation.py was wrong (issue: PKI
# test-env injection design doc, finding #5) and is isolated here instead.
FRESH_PKI_PORT_VARS=(
    "PKI_HTTPS_PORT=5182" # PKI nginx mTLS listener  → :8443
    "PKI_HTTP_PORT=5187"  # PKI nginx plain listener → :8080
)

main() {
    opentr_link_worktree_env
    local shell_footprint="${OT_FOOTPRINT:-}"
    opentr_load_env
    # OT_FOOTPRINT from the shell wins over .env, as in opentranscribe.sh (plan 05, FP-4).
    [ -z "$shell_footprint" ] || OT_FOOTPRINT="$shell_footprint"
    opentr_default_optional_env
    opentr_export_build_identity

    if [ $# -eq 0 ]; then
        show_help
        exit 0
    fi

    # The footprint's row and overlay, for every command that addresses the stack. `footprint`
    # and `doctor` read a bad OT_FOOTPRINT themselves, so they can report and repair it.
    case "$1" in
        data-paths | help | --help | -h | footprint | doctor) ;;
        *) opentr_footprint_apply ;;
    esac

    # Check Docker is available for all commands EXCEPT purely read-only ones that
    # must work even when the daemon is down/recovering (data-paths, help). A
    # start --dry-run also skips it — it never talks to Docker.
    case "$1" in
        data-paths | help | --help | -h) ;;
        start)
            case " $* " in
                *" --dry-run "* | *" --help "* | *" -h "*) ;;
                *) check_docker ;;
            esac
            ;;
        *) check_docker ;;
    esac

    opentr_dispatch "$@"
    # The dispatcher's status is the last command the chosen arm ran. A bare `exit 0` here
    # discarded it, so `healthcheck-all` and the restart-* commands reported success to CI
    # after returning non-zero.
    exit $?
}

main "$@"
