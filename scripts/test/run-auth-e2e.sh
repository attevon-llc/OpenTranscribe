#!/bin/bash
# shellcheck disable=SC2329 # the cleanup function is installed with `trap` and ShellCheck 0.12 reports a trap handler as never invoked when the script also calls `exit` (inventory/shell.md F6); the helpers it calls are reached only from it
# shellcheck disable=SC2034 # RESULT_* and COUNT_* variables are used via indirect expansion in print_summary()
#
# Master Auth E2E Test Runner
#
# Runs all authentication E2E tests — Local, LDAP/AD, Keycloak/OIDC, PKI, MFA —
# with zero human intervention. Starts containers, creates users, configures auth,
# runs Playwright browser tests, reports results, cleans up.
#
# Usage:
#   ./scripts/test/run-auth-e2e.sh                   # Run all tests
#   ./scripts/test/run-auth-e2e.sh --headed          # Show browser on XRDP
#   ./scripts/test/run-auth-e2e.sh --skip-pki        # Skip PKI tests
#   ./scripts/test/run-auth-e2e.sh --cleanup         # Remove test containers after
#   ./scripts/test/run-auth-e2e.sh --fresh NAME      # Target the otfresh-NAME stack, never the live one
#   ./scripts/test/run-auth-e2e.sh --help            # Show all options
#
# Prerequisites:
#   - Dev environment running: ./opentr.sh start dev
#   - Python venv with playwright, pyotp: source backend/venv/bin/activate
#   - ldap-utils package installed: sudo apt install ldap-utils
#

set -euo pipefail

# ============================================================================
# Configuration
# ============================================================================
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# The stack under test is resolved through compose labels and its OBSERVED ports (never the stock
# ports, which may belong to another stack); st_target also exports COMPOSE_PROJECT_NAME.
# shellcheck source=../lib/stack-target.sh
source "${SCRIPT_DIR}/../lib/stack-target.sh"
# shellcheck source=../lib/host-churn-guard.sh
source "${SCRIPT_DIR}/../lib/host-churn-guard.sh"
# --fresh is read before the full parse below because the target decides every URL and port.
FRESH_NAME=""
_args=("$@")
for _i in "${!_args[@]}"; do
    case "${_args[$_i]}" in
        --fresh=*) FRESH_NAME="${_args[$_i]#--fresh=}" ;;
        --fresh) FRESH_NAME="${_args[$((_i + 1))]:-}" ;;
    esac
done
FRESH_ARGS=()
[ -n "$FRESH_NAME" ] && FRESH_ARGS=(--fresh "$FRESH_NAME")
st_target ${FRESH_ARGS[@]+"${FRESH_ARGS[@]}"} || exit $?
BACKEND_URL="${E2E_BACKEND_URL:-http://localhost:${BACKEND_PORT}}"
FRONTEND_URL="${E2E_FRONTEND_URL:-http://localhost:${FRONTEND_PORT}}"
# The PKI frontend is a container THIS script starts, so its host port is an input: a free one.
PKI_HTTPS_PORT="${PKI_HTTPS_PORT:-$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')}"
PKI_URL="${PKI_E2E_URL:-https://localhost:${PKI_HTTPS_PORT}}"
ADMIN_EMAIL="admin@example.com"
ADMIN_PASSWORD="password"
PKI_CONTAINER_NAME="${ST_PROJECT}-frontend-pki"
PKI_IMAGE_TAG="opentranscribe-frontend:pki-test"
VENV_PATH="${PROJECT_ROOT}/backend/venv"
TESTS_DIR="${PROJECT_ROOT}/backend/tests/e2e"
SCREENSHOT_DIR="${TESTS_DIR}/screenshots"

# Resolve the live stack's compose project and any container in it BY LABEL. Shared with
# scripts/lib/dev-test-overlays.sh rather than reimplemented — see that file's header for the
# two guesses (directory name, hardcoded container_name) this replaces, and why both are wrong
# from a git worktree or a --fresh stack.
# shellcheck source=../lib/compose-project.sh
source "${SCRIPT_DIR}/../lib/compose-project.sh"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

# Phase results (exit codes)
RESULT_auth_buttons="SKIP"
RESULT_ldap_keycloak="SKIP"
RESULT_pki="SKIP"
RESULT_mfa="SKIP"
COUNT_auth_buttons=0
COUNT_ldap_keycloak=0
COUNT_pki=0
COUNT_mfa=0

# Flags
SKIP_AUTH_BUTTONS=false
SKIP_LDAP=false
SKIP_PKI=false
SKIP_MFA=false
HEADED=false
DISPLAY_VAL=":13"
DO_CLEANUP=false
VERBOSE=false
DEV_FRONTEND_STOPPED=false
# Set by phase 2, PER SERVICE, when THIS run brought that overlay up, so --cleanup only tears
# down what it started and never removes an IdP the operator had running beforehand — the same
# "not ours to stop" rule scripts/lib/dev-test-overlays.sh follows. Two separate flags, not one:
# LLDAP and Keycloak are independently already-up-or-not, and a single shared boolean covering
# both meant that starting just one of them (because the other was already running) still made
# cleanup stop and remove BOTH — including the one the operator had running before this script
# ever ran.
LLDAP_OVERLAY_STARTED=false
KEYCLOAK_OVERLAY_STARTED=false

# ============================================================================
# Argument parsing
# ============================================================================
show_help() {
    cat <<'EOF'
Usage: scripts/test/run-auth-e2e.sh [OPTIONS]

Runs all authentication E2E browser tests automatically.

Options:
  --skip-auth-buttons    Skip basic auth buttons tests
  --skip-ldap            Skip LDAP/Keycloak tests
  --skip-pki             Skip PKI/certificate tests
  --skip-mfa             Skip MFA/TOTP tests
  --headed               Show browser window (for XRDP debugging)
  --display=:N           Set DISPLAY for headed mode (default: :13)
  --cleanup              Remove LLDAP/Keycloak containers after tests
  --verbose              Full pytest output (-v --tb=long)
  --fresh NAME           Test the otfresh-NAME stack (./opentr.sh start dev --fresh NAME):
                         IdP overlays start inside it and every port is the one it publishes
  --help                 Show this help message

Environment Variables:
  E2E_FRONTEND_URL       Frontend URL (default: the resolved stack's frontend)
  E2E_BACKEND_URL        Backend URL (default: the resolved stack's backend)
  PKI_E2E_URL            PKI HTTPS URL (default: a free port, published by this script)

Examples:
  ./scripts/test/run-auth-e2e.sh                        # Run all tests
  ./scripts/test/run-auth-e2e.sh --headed               # Watch tests in browser
  ./scripts/test/run-auth-e2e.sh --skip-pki --skip-mfa  # Just local + LDAP/KC
  ./scripts/test/run-auth-e2e.sh --cleanup              # Tear down after tests
EOF
    exit 0
}

while [ $# -gt 0 ]; do
    arg="$1"
    shift
    case "$arg" in
        --fresh) shift ;; # value already read above
        --fresh=*) ;;
        --skip-auth-buttons) SKIP_AUTH_BUTTONS=true ;;
        --skip-ldap) SKIP_LDAP=true ;;
        --skip-pki) SKIP_PKI=true ;;
        --skip-mfa) SKIP_MFA=true ;;
        --headed) HEADED=true ;;
        --display=*) DISPLAY_VAL="${arg#--display=}" ;;
        --cleanup) DO_CLEANUP=true ;;
        --verbose) VERBOSE=true ;;
        --help | -h) show_help ;;
        *)
            echo -e "${RED}Unknown option: $arg${NC}"
            show_help
            ;;
    esac
done
if [ -n "$FRESH_NAME" ] && [ "${ST_PROJECT}" != "otfresh-${FRESH_NAME}" ]; then
    echo -e "${RED}--fresh ${FRESH_NAME} resolved to project '${ST_PROJECT}', not otfresh-${FRESH_NAME}${NC}" >&2
    exit 20
fi

# Build pytest args
PYTEST_ARGS="-v"
if [ "$HEADED" = true ]; then
    export DISPLAY="$DISPLAY_VAL"
    PYTEST_ARGS="$PYTEST_ARGS --headed"
fi
if [ "$VERBOSE" = true ]; then
    PYTEST_ARGS="$PYTEST_ARGS --tb=long"
else
    PYTEST_ARGS="$PYTEST_ARGS --tb=short"
fi

# ============================================================================
# Helper functions
# ============================================================================
log_phase() {
    echo -e "\n${BOLD}${BLUE}════════════════════════════════════════════════════════════════${NC}"
    echo -e "${BOLD}${BLUE}  $1${NC}"
    echo -e "${BOLD}${BLUE}════════════════════════════════════════════════════════════════${NC}\n"
}
log_step() { echo -e "${CYAN}  → $1${NC}"; }
log_ok() { echo -e "${GREEN}  ✓ $1${NC}"; }
log_warn() { echo -e "${YELLOW}  ⚠ $1${NC}"; }
log_err() { echo -e "${RED}  ✗ $1${NC}"; }

# shellcheck source=scripts/lib/port.sh
source "$SCRIPT_DIR/../lib/port.sh"

wait_for_port() {
    local port=$1 max_wait=$2 label=$3
    log_step "Waiting for $label (port $port)..."
    for _i in $(seq 1 "$max_wait"); do
        if port_open "$port"; then
            log_ok "$label is ready"
            return 0
        fi
        sleep 1
    done
    log_err "$label failed to start within ${max_wait}s"
    return 1
}

wait_for_http() {
    local url=$1 max_wait=$2 label=$3
    log_step "Waiting for $label..."
    for _i in $(seq 1 "$max_wait"); do
        if curl -sf -o /dev/null "$url" 2>/dev/null; then
            log_ok "$label is ready"
            return 0
        fi
        sleep 1
    done
    log_err "$label not ready within ${max_wait}s ($url)"
    return 1
}

get_admin_token() {
    local resp
    resp=$(curl -sf -X POST "${BACKEND_URL}/api/auth/token" \
        -d "username=${ADMIN_EMAIL}&password=${ADMIN_PASSWORD}" 2>/dev/null) || return 1

    # Check if MFA is required
    if echo "$resp" | python3 -c "import sys,json; d=json.load(sys.stdin); sys.exit(0 if d.get('mfa_required') else 1)" 2>/dev/null; then
        log_warn "Admin login requires MFA — resetting via docker exec"
        reset_admin_mfa_db
        # Retry login
        resp=$(curl -sf -X POST "${BACKEND_URL}/api/auth/token" \
            -d "username=${ADMIN_EMAIL}&password=${ADMIN_PASSWORD}" 2>/dev/null) || return 1
    fi

    echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])"
}

restore_admin_local_auth() {
    # Defensive safety net, kept in cleanup_on_exit's unconditional teardown path.
    # PKI Phase 3 (issue #593) no longer authenticates as admin@example.com — it uses a
    # separate pkiadmin@example.com identity instead — so this is normally a no-op
    # ("Admin already has local auth"). It stays in case some other phase or a future
    # change ever converts the shared admin account's auth_type again.
    docker exec "$(st_container backend)" python3 -c "
import os, sys
sys.path.insert(0, '/app')
os.environ.setdefault('POSTGRES_HOST', 'postgres')
from passlib.context import CryptContext
from app.db.base import SessionLocal
from app.models.user import User
pwd_context = CryptContext(schemes=['bcrypt'], deprecated='auto')
db = SessionLocal()
user = db.query(User).filter(User.email=='${ADMIN_EMAIL}').first()
if user and user.auth_type != 'local':
    user.auth_type = 'local'
    user.hashed_password = pwd_context.hash('${ADMIN_PASSWORD}')
    db.commit()
    print('Admin restored to local auth')
elif user:
    print('Admin already has local auth')
else:
    print('Admin user not found')
db.close()
" 2>/dev/null || log_warn "Could not restore admin to local auth"
}

reset_admin_mfa_db() {
    # Reset MFA for admin user and clean up MFA test users
    docker exec "$(st_container backend)" python3 -c "
import os, sys
sys.path.insert(0, '/app')
os.environ.setdefault('POSTGRES_HOST', 'postgres')
from app.db.base import SessionLocal
from app.models.user import User
from app.models.user_mfa import UserMFA
db = SessionLocal()
# Reset admin MFA
user = db.query(User).filter(User.email=='${ADMIN_EMAIL}').first()
if user:
    mfa = db.query(UserMFA).filter(UserMFA.user_id==user.id).first()
    if mfa:
        db.delete(mfa)
        print('MFA deleted for admin user')
# Clean up MFA E2E test users
for u in db.query(User).filter(User.email.like('mfa-e2e-%')).all():
    mfa = db.query(UserMFA).filter(UserMFA.user_id==u.id).first()
    if mfa: db.delete(mfa)
    db.delete(u)
    print(f'Cleaned up test user {u.email}')
db.commit()
db.close()
" 2>/dev/null || log_warn "Could not reset MFA state via docker exec"
}

extract_test_counts() {
    # Parse pytest output for pass/fail counts
    # Returns "passed" count from last line like "X passed, Y failed in Zs"
    local output="$1"
    echo "$output" | grep -oP '\d+ passed' | grep -oP '\d+' | tail -1
}

# ============================================================================
# Cleanup trap — always runs on exit
# ============================================================================
cleanup_on_exit() {
    local exit_code=$?

    echo ""
    log_phase "Cleanup"

    # 1. Remove PKI frontend container if still running
    # `-n "$(...)"`, never `| grep -q .`. This script runs under `set -euo pipefail`;
    # `grep -q` exits at its first match, `docker ps` can take SIGPIPE (141), and `pipefail`
    # turns that MATCH into a non-match — so a still-running PKI frontend reads as absent and
    # this cleanup arm is skipped, leaking a container that holds the port the next run needs.
    if [ -n "$(docker ps -q --filter "name=^${PKI_CONTAINER_NAME}\$" 2>/dev/null)" ]; then
        log_step "Stopping PKI frontend container..."
        docker stop "${PKI_CONTAINER_NAME}" 2>/dev/null
        docker rm "${PKI_CONTAINER_NAME}" 2>/dev/null
        log_ok "PKI container removed"
    fi

    # 2. Restart dev frontend if it was stopped
    if [ "$DEV_FRONTEND_STOPPED" = true ]; then
        log_step "Restarting dev frontend..."
        docker start "${DEV_FRONTEND_CONTAINER:-}" >/dev/null 2>&1
        log_ok "Dev frontend restarted"
    fi

    # 3. Restore auth config defaults
    local token
    token=$(get_admin_token 2>/dev/null) || true
    if [ -n "$token" ]; then
        # Disable PKI
        curl -sf -X PUT "${BACKEND_URL}/api/admin/auth-config/pki" \
            -H "Authorization: Bearer $token" \
            -H "Content-Type: application/json" \
            -d '{"pki_enabled": "false"}' >/dev/null 2>&1 || true

        # Disable MFA
        curl -sf -X PUT "${BACKEND_URL}/api/admin/auth-config/mfa" \
            -H "Authorization: Bearer $token" \
            -H "Content-Type: application/json" \
            -d '{"mfa_enabled": "false", "mfa_required": "false"}' >/dev/null 2>&1 || true

        log_ok "Auth config restored to defaults"
    fi

    # 4. Reset admin MFA state and restore local auth
    reset_admin_mfa_db
    restore_admin_local_auth

    # 5. Optional: remove the IdP containers THIS RUN started — per service, never both just
    #    because one of them was.
    #
    # Resolved by compose PROJECT+SERVICE label, for the same reason phase 2 starts them through
    # ./opentr.sh: `docker compose -f docker-compose.<idp>.yml down` derives the project from the
    # current directory's name and, from a git worktree, tears down a project that does not
    # exist — reporting success while leaving both IdPs running. Keycloak also declares no
    # container_name, so a name filter could not find it under any spelling.
    #
    # Guarded per-service on {LLDAP,KEYCLOAK}_OVERLAY_STARTED so a --cleanup run never removes
    # an IdP the operator had up before this script ran ("not ours to stop", per
    # scripts/lib/dev-test-overlays.sh) — a single shared flag previously stopped/removed BOTH
    # containers even when only one of them was started by this run.
    # BEGIN idp-cleanup-loop
    if [ "$DO_CLEANUP" = true ] && { [ "$LLDAP_OVERLAY_STARTED" = true ] || [ "$KEYCLOAK_OVERLAY_STARTED" = true ]; }; then
        log_step "Removing the IdP containers this run started..."
        local idp_svc idp_container idp_started
        for idp_svc in lldap keycloak; do
            case "$idp_svc" in
                lldap) idp_started="$LLDAP_OVERLAY_STARTED" ;;
                keycloak) idp_started="$KEYCLOAK_OVERLAY_STARTED" ;;
            esac
            [ "$idp_started" = true ] || continue
            idp_container="$(overlay_container_name "$idp_svc")"
            if [ -n "$idp_container" ]; then
                docker stop "$idp_container" >/dev/null 2>&1 || true
                docker rm "$idp_container" >/dev/null 2>&1 || true
            fi
        done
        log_ok "Test containers removed"
    elif [ "$DO_CLEANUP" = true ]; then
        log_ok "IdP containers were already running before this run — left alone"
    fi
    # END idp-cleanup-loop

    # 6. Print summary
    print_summary

    exit $exit_code
}

trap cleanup_on_exit EXIT

# ============================================================================
# Phase 0: Prerequisites
# ============================================================================
check_prerequisites() {
    log_phase "Phase 0: Prerequisites Check"

    # Docker running
    log_step "Checking Docker..."
    if ! docker info >/dev/null 2>&1; then
        log_err "Docker is not running"
        exit 1
    fi
    log_ok "Docker is running"

    # Dev environment up
    log_step "Checking dev environment..."
    if ! curl -sf "${BACKEND_URL}/api/auth/methods" >/dev/null 2>&1; then
        log_err "Backend not responding at ${BACKEND_URL}"
        echo "  Start the stack first: ./opentr.sh start dev ${FRESH_ARGS[*]}"
        exit 1
    fi
    log_ok "Backend is running at ${BACKEND_URL}"

    if ! port_open "${FRONTEND_PORT}"; then
        log_err "Frontend not responding at port ${FRONTEND_PORT}"
        exit 1
    fi
    log_ok "Frontend is running at ${FRONTEND_URL}"

    # Docker network
    log_step "Checking Docker network..."
    if ! docker network inspect ${ST_PROJECT}_default >/dev/null 2>&1; then
        log_err "Docker network '${ST_PROJECT}_default' does not exist"
        exit 1
    fi
    log_ok "Docker network exists"

    # Python venv
    log_step "Checking Python virtual environment..."
    if [ ! -f "${VENV_PATH}/bin/activate" ]; then
        log_err "Python venv not found at ${VENV_PATH}"
        exit 1
    fi
    # the venv activate script is generated at install time and cannot be followed statically
    # shellcheck disable=SC1091
    source "${VENV_PATH}/bin/activate"
    log_ok "Python venv activated"

    # Playwright
    log_step "Checking Playwright..."
    if ! python3 -c "import playwright" 2>/dev/null; then
        log_err "Playwright not installed. Run: pip install pytest-playwright && playwright install chromium"
        exit 1
    fi
    log_ok "Playwright available"

    # ldap-utils (needed for LDAP tests)
    if [ "$SKIP_LDAP" = false ]; then
        log_step "Checking ldap-utils..."
        if ! command -v ldappasswd >/dev/null 2>&1; then
            log_err "ldappasswd not found. Run: sudo apt install ldap-utils"
            exit 1
        fi
        log_ok "ldap-utils installed"
    fi

    # pyotp (needed for MFA tests)
    if [ "$SKIP_MFA" = false ]; then
        log_step "Checking pyotp..."
        if ! python3 -c "import pyotp" 2>/dev/null; then
            log_err "pyotp not installed. Run: pip install pyotp"
            exit 1
        fi
        log_ok "pyotp available"
    fi

    # PKI certificates
    if [ "$SKIP_PKI" = false ]; then
        log_step "Checking PKI certificates..."
        if [ ! -f "${PROJECT_ROOT}/scripts/ops/pki/test-certs/ca/ca.crt" ]; then
            log_warn "Test CA not found, generating PKI certificates..."
            "${PROJECT_ROOT}/scripts/ops/pki/setup-test-pki.sh"
        fi
        if [ ! -f "${PROJECT_ROOT}/scripts/ops/pki/test-certs/nginx/server.key" ]; then
            log_warn "Server cert not found, generating..."
            openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
                -keyout "${PROJECT_ROOT}/scripts/ops/pki/test-certs/nginx/server.key" \
                -out "${PROJECT_ROOT}/scripts/ops/pki/test-certs/nginx/server.crt" \
                -subj "/CN=localhost" 2>/dev/null
        fi
        log_ok "PKI certificates ready"
    fi

    # Create screenshot directory
    mkdir -p "$SCREENSHOT_DIR"

    echo ""
    log_ok "All prerequisites satisfied"
}

# ============================================================================
# Phase 1: Auth Buttons
# ============================================================================
phase_1_auth_buttons() {
    log_phase "Phase 1: Auth Buttons & Local Login"

    local output
    if output=$(python3 -m pytest "${TESTS_DIR}/test_auth_buttons.py" $PYTEST_ARGS \
        --screenshot only-on-failure --output="$SCREENSHOT_DIR" 2>&1); then
        RESULT_auth_buttons=0
        COUNT_auth_buttons=$(extract_test_counts "$output")
        log_ok "Auth buttons tests passed (${COUNT_auth_buttons:-?} tests)"
    else
        RESULT_auth_buttons=$?
        COUNT_auth_buttons=$(extract_test_counts "$output")
        log_err "Auth buttons tests failed"
        echo "$output" | tail -60
    fi
}

# ============================================================================
# Phase 2: LDAP + Keycloak
# ============================================================================
phase_2_ldap_keycloak() {
    log_phase "Phase 2: LDAP/AD & Keycloak/OIDC"

    # Bring up whichever IdPs are missing, through ./opentr.sh — ONE batched call.
    #
    # This is a DEV script driving the DEV stack, so opentr.sh is the correct entry point
    # (unlike scripts/release-tests/*, which must use the shipped opentranscribe.sh because
    # that is what a real self-hoster has). It owns the compose chain, so the overlays land in
    # the SAME project — and therefore the same network — as the backend that has to reach them.
    #
    # What this replaces, and why it was a bug rather than a style preference: two bare
    # `docker compose -f docker-compose.<idp>.yml up -d` calls. Compose derives the project
    # from the CURRENT DIRECTORY's name, so that only worked while the checkout happened to be
    # named after the live stack's compose project. From a git worktree (.claude/worktrees/<name>,
    # which this repo uses routinely) it creates a NEW project on a NEW network — measured with
    # a throwaway project: the container joined `base_default` instead of `<project>_default`
    # and could not resolve a sibling container by name at all. The backend would then fail
    # every LDAP bind and OIDC discovery, which reads exactly like an auth bug. Both overlay
    # files say so in their own headers: "./opentr.sh is the only supported entry point".
    #
    # Batched into one call for the same reason scripts/lib/dev-test-overlays.sh batches:
    # each `opentr.sh start dev` reconciles the whole chain, so two sequential calls would
    # bring the first overlay up and then immediately re-resolve without it.
    # BEGIN idp-start-flags
    local idp_flags=()
    local start_lldap=false start_keycloak=false
    # Ports are the ones st_target OBSERVED on this project's containers: unset means the IdP is
    # not running here. A stock default (3890/8180) would find the live stack's IdP from a
    # --fresh run and skip starting the fresh stack's own.
    # LDAPS is required too: a container started before the LDAPS overlay existed has only LDAP.
    if [ -n "${LDAP_TEST_PORT:-}" ] && [ -n "${LDAP_TEST_LDAPS_PORT:-}" ] &&
        port_open "$LDAP_TEST_PORT" && port_open "$LDAP_TEST_LDAPS_PORT"; then
        log_ok "LLDAP already running"
    else
        idp_flags+=(--with-ldap-test)
        start_lldap=true
    fi
    if [ -n "${KEYCLOAK_PORT:-}" ] && port_open "$KEYCLOAK_PORT"; then
        log_ok "Keycloak already running"
    else
        idp_flags+=(--with-keycloak-test)
        start_keycloak=true
    fi
    # END idp-start-flags

    if [ ${#idp_flags[@]} -gt 0 ]; then
        log_step "Starting IdP overlays via ./opentr.sh: ${idp_flags[*]}"
        # BEGIN idp-start-call
        # OT_GATE_START_FLAGS: how the caller started this stack's images (the release `test`
        # stage exports `--local-images <version>`), honoured as start_stack_or_die in
        # scripts/lib/dev-test-overlays.sh honours it. Without it this start passes `--build` and
        # swaps the built legs for dev builds while the auth tests run.
        local gate_start_flags=()
        read -r -a gate_start_flags <<<"${OT_GATE_START_FLAGS:-}"
        if ! (cd "$PROJECT_ROOT" && ./opentr.sh start dev ${FRESH_ARGS[@]+"${FRESH_ARGS[@]}"} \
            ${gate_start_flags[@]+"${gate_start_flags[@]}"} "${idp_flags[@]}" >/dev/null 2>&1); then
            log_err "failed to start IdP overlays — run './opentr.sh start dev ${FRESH_ARGS[*]} ${gate_start_flags[*]} ${idp_flags[*]}' to see why"
            return 1
        fi
        # END idp-start-call
        # BEGIN idp-mark-started
        # Marked per service that THIS invocation actually started — not "any overlay flag was
        # passed" — so a run that only started Keycloak (because LLDAP was already up) does not
        # later tell cleanup it is also responsible for LLDAP.
        [ "$start_lldap" = true ] && LLDAP_OVERLAY_STARTED=true
        [ "$start_keycloak" = true ] && KEYCLOAK_OVERLAY_STARTED=true
        # END idp-mark-started
    fi

    # Wait on the ports regardless of who started the containers: "already running" above only
    # proves the port is bound, and a batched start returns as soon as compose has created the
    # containers, not when Keycloak has finished booting.
    # Re-resolve: the overlays started above publish ports st_target could not observe before.
    st_target --project "$ST_PROJECT" || {
        log_err "could not re-resolve project $ST_PROJECT"; return 1
    }
    local p
    for p in LDAP_TEST_PORT LDAP_TEST_LDAPS_PORT LDAP_TEST_UI_PORT KEYCLOAK_PORT; do
        [ -n "${!p:-}" ] || {
            log_err "$p not published by project $ST_PROJECT"; return 1
        }
    done
    # The test fixtures read these (test_ldap_oidc.py), the same exports run-e2e.sh makes.
    export KEYCLOAK_URL="http://localhost:${KEYCLOAK_PORT}"
    export LLDAP_URL="http://localhost:${LDAP_TEST_UI_PORT}"
    export LLDAP_LDAP_PORT="${LDAP_TEST_PORT}"
    wait_for_port "$LDAP_TEST_PORT" 30 "LLDAP (LDAP)" || return 1
    wait_for_port "$LDAP_TEST_LDAPS_PORT" 30 "LLDAP (LDAPS)" || return 1
    wait_for_port "$LDAP_TEST_UI_PORT" 30 "LLDAP (Web UI)" || return 1
    wait_for_port "$KEYCLOAK_PORT" 120 "Keycloak" || return 1
    # Keycloak serves its port before the realm endpoints are ready: poll the master realm's
    # discovery document (bounded) instead of a fixed sleep.
    wait_for_http "${KEYCLOAK_URL}/realms/master/.well-known/openid-configuration" 60 "Keycloak realm endpoints" || return 1

    # Run LDAP/Keycloak E2E tests
    # The test file's session-scoped fixtures handle user creation and auth config
    local output
    if output=$(RUN_AUTH_E2E=true python3 -m pytest "${TESTS_DIR}/test_ldap_oidc.py" $PYTEST_ARGS \
        --screenshot only-on-failure --output="$SCREENSHOT_DIR" 2>&1); then
        RESULT_ldap_keycloak=0
        COUNT_ldap_keycloak=$(extract_test_counts "$output")
        log_ok "LDAP/Keycloak tests passed (${COUNT_ldap_keycloak:-?} tests)"
    else
        RESULT_ldap_keycloak=$?
        COUNT_ldap_keycloak=$(extract_test_counts "$output")
        log_err "LDAP/Keycloak tests failed"
        echo "$output" | tail -60
    fi
}

# ============================================================================
# Phase 3: PKI
# ============================================================================
phase_3_pki() {
    log_phase "Phase 3: PKI/X.509 Certificate Authentication"

    # Step 1: Build frontend prod image from source (nginx-based, required for mTLS)
    # Always build from current source to ensure JS assets match the running frontend code
    log_step "Building frontend production image for PKI (from source)..."
    if ! docker build -t "${PKI_IMAGE_TAG}" \
        -f "${PROJECT_ROOT}/frontend/Dockerfile.prod" \
        "${PROJECT_ROOT}/frontend/"; then
        log_err "Failed to build frontend production image"
        RESULT_pki=1
        return 1
    fi
    log_ok "Frontend production image built"

    # Step 2: Stop the dev frontend container.
    #
    # Resolved by compose PROJECT+SERVICE label, not `docker compose stop frontend`. The latter
    # derives the project from the current directory's name, so from a git worktree it targets a
    # project with no containers and silently does nothing — the dev frontend keeps its port and
    # the PKI overlay's restore step is a no-op too. See scripts/lib/compose-project.sh.
    local dev_frontend
    dev_frontend="$(overlay_container_name frontend)"
    if [ -z "$dev_frontend" ]; then
        log_err "no running 'frontend' container in compose project '$(compose_project_name)' — is the dev stack up?"
        RESULT_pki=1
        return 1
    fi
    log_step "Stopping dev frontend ($dev_frontend) for PKI overlay..."
    docker stop "$dev_frontend" >/dev/null 2>&1
    DEV_FRONTEND_CONTAINER="$dev_frontend"
    DEV_FRONTEND_STOPPED=true
    log_ok "Dev frontend stopped"

    # Step 3: Remove any previous PKI container
    docker stop "${PKI_CONTAINER_NAME}" 2>/dev/null || true
    docker rm "${PKI_CONTAINER_NAME}" 2>/dev/null || true

    # Step 4: Run temporary PKI frontend container on the main network
    log_step "Starting PKI frontend container with mTLS..."
    if ! docker run -d \
        --name "${PKI_CONTAINER_NAME}" \
        --network ${ST_PROJECT}_default \
        -v "${PROJECT_ROOT}/frontend/nginx-pki.conf:/etc/nginx/templates/default.conf.template:ro" \
        -v "${PROJECT_ROOT}/scripts/pki/test-certs/nginx/server.crt:/etc/nginx/certs/server.crt:ro" \
        -v "${PROJECT_ROOT}/scripts/pki/test-certs/nginx/server.key:/etc/nginx/certs/server.key:ro" \
        -v "${PROJECT_ROOT}/scripts/pki/test-certs/ca/ca.crt:/etc/nginx/certs/ca.crt:ro" \
        -p "${PKI_HTTPS_PORT}:8443" \
        -p "${PKI_HTTP_PORT:-5187}:8080" \
        "${PKI_IMAGE_TAG}"; then
        log_err "Failed to start PKI frontend container"
        RESULT_pki=1
        return 1
    fi
    wait_for_port "${PKI_HTTPS_PORT}" 30 "PKI Frontend (HTTPS)" || {
        RESULT_pki=1; return 1
    }

    # Step 5: Enable PKI in backend auth config with admin DN
    log_step "Enabling PKI authentication in backend..."
    local token
    token=$(get_admin_token) || {
        log_err "Failed to get admin token"
        RESULT_pki=1; return 1
    }

    # Get the pkiadmin cert DN for PKI_ADMIN_DNS. Deliberately NOT clients/admin.crt
    # (issue #593): that cert's email is admin@example.com, which collides with the
    # shared dev super_admin account — auth/account_linking.assert_email_link_permitted()
    # refuses ANY email-matched link onto a super_admin unconditionally, so logging in
    # with admin.p12 always 401'd once that guard shipped. pkiadmin.crt (email
    # pkiadmin@example.com) has no pre-existing DB row, so PKI JIT-provisions a fresh
    # account at the 'admin' role instead — no collision, and the real admin@example.com
    # super_admin account is never touched by this phase at all.
    local admin_dn
    admin_dn=$(openssl x509 -in "${PROJECT_ROOT}/scripts/ops/pki/test-certs/clients/pkiadmin.crt" -noout -subject -nameopt RFC2253 2>/dev/null | sed 's/^subject=//')

    curl -sf -X PUT "${BACKEND_URL}/api/admin/auth-config/pki" \
        -H "Authorization: Bearer $token" \
        -H "Content-Type: application/json" \
        -d "{\"pki_enabled\": \"true\", \"pki_admin_dns\": \"${admin_dn}\"}" >/dev/null 2>&1
    log_ok "PKI enabled in backend (admin DN: ${admin_dn})"

    # Step 6: Run PKI E2E tests
    local output
    if output=$(RUN_PKI_E2E=true PKI_E2E_URL="${PKI_URL}" \
        python3 -m pytest "${TESTS_DIR}/test_pki.py" $PYTEST_ARGS \
        --screenshot only-on-failure --output="$SCREENSHOT_DIR" 2>&1); then
        RESULT_pki=0
        COUNT_pki=$(extract_test_counts "$output")
        log_ok "PKI tests passed (${COUNT_pki:-?} tests)"
    else
        RESULT_pki=$?
        COUNT_pki=$(extract_test_counts "$output")
        log_err "PKI tests failed"
        echo "$output" | tail -60
    fi

    # Step 7: Restore — PKI container cleanup and frontend restart happen in cleanup_on_exit
    log_step "Stopping PKI frontend container..."
    docker stop "${PKI_CONTAINER_NAME}" 2>/dev/null
    docker rm "${PKI_CONTAINER_NAME}" 2>/dev/null

    log_step "Restarting dev frontend..."
    docker start "${DEV_FRONTEND_CONTAINER:-}" >/dev/null 2>&1
    DEV_FRONTEND_STOPPED=false
    wait_for_port "${FRONTEND_PORT}" 30 "Dev Frontend" || true

    # Note (issue #593): this phase used to log in with a cert whose email matched
    # admin@example.com, converting the shared dev super_admin account to auth_type='pki'
    # and requiring restore_admin_local_auth() here to convert it back. It now logs in
    # with pkiadmin@example.com (a distinct, PKI-only account — see phase_3_pki's Step 5
    # comment), so admin@example.com is never touched by this phase and there is nothing
    # to restore. cleanup_on_exit's own restore_admin_local_auth() call remains as a
    # defensive no-op in case any OTHER phase ever converts it.

    # Disable PKI
    token=$(get_admin_token 2>/dev/null) || true
    if [ -n "$token" ]; then
        curl -sf -X PUT "${BACKEND_URL}/api/admin/auth-config/pki" \
            -H "Authorization: Bearer $token" \
            -H "Content-Type: application/json" \
            -d '{"pki_enabled": "false"}' >/dev/null 2>&1 || true
    fi
    log_ok "Dev environment restored"
}

# ============================================================================
# Phase 4: MFA
# ============================================================================
phase_4_mfa() {
    log_phase "Phase 4: MFA/TOTP Multi-Factor Authentication"

    # Step 1: Reset admin MFA state (clean slate)
    log_step "Resetting admin MFA state..."
    reset_admin_mfa_db

    # Step 2: Enable MFA globally via admin API
    log_step "Enabling MFA globally..."
    local token
    token=$(get_admin_token) || {
        log_err "Failed to get admin token"
        RESULT_mfa=1; return 1
    }
    curl -sf -X PUT "${BACKEND_URL}/api/admin/auth-config/mfa" \
        -H "Authorization: Bearer $token" \
        -H "Content-Type: application/json" \
        -d '{"mfa_enabled": "true", "mfa_required": "false"}' >/dev/null 2>&1
    log_ok "MFA enabled globally"

    # Step 3: Run MFA E2E tests
    local output
    if output=$(python3 -m pytest "${TESTS_DIR}/test_mfa.py" $PYTEST_ARGS \
        --screenshot only-on-failure --output="$SCREENSHOT_DIR" 2>&1); then
        RESULT_mfa=0
        COUNT_mfa=$(extract_test_counts "$output")
        log_ok "MFA tests passed (${COUNT_mfa:-?} tests)"
    else
        RESULT_mfa=$?
        COUNT_mfa=$(extract_test_counts "$output")
        log_err "MFA tests failed"
        echo "$output" | tail -60
    fi

    # Step 4: Cleanup — disable MFA and reset admin state
    log_step "Disabling MFA and resetting admin state..."
    reset_admin_mfa_db
    token=$(get_admin_token 2>/dev/null) || true
    if [ -n "$token" ]; then
        curl -sf -X PUT "${BACKEND_URL}/api/admin/auth-config/mfa" \
            -H "Authorization: Bearer $token" \
            -H "Content-Type: application/json" \
            -d '{"mfa_enabled": "false", "mfa_required": "false"}' >/dev/null 2>&1 || true
    fi
    log_ok "MFA disabled and admin state reset"
}

# ============================================================================
# Result summary
# ============================================================================
print_summary() {
    echo ""
    echo -e "${BOLD}================================================================${NC}"
    echo -e "${BOLD}  Authentication E2E Test Summary${NC}"
    echo -e "${BOLD}================================================================${NC}"
    echo ""

    local total_passed=0
    local any_failed=false

    for phase in auth_buttons ldap_keycloak pki mfa; do
        local result_var="RESULT_${phase}"
        local count_var="COUNT_${phase}"
        local result="${!result_var}"
        local count="${!count_var}"

        case "$result" in
            0)
                printf "  ${GREEN}%-22s PASSED (%s tests)${NC}\n" "$phase" "${count:-?}"
                total_passed=$((total_passed + ${count:-0}))
                ;;
            SKIP)
                printf "  ${YELLOW}%-22s SKIPPED${NC}\n" "$phase"
                ;;
            *)
                printf "  ${RED}%-22s FAILED (exit=$result)${NC}\n" "$phase"
                any_failed=true
                ;;
        esac
    done

    echo ""
    if [ "$any_failed" = true ]; then
        echo -e "  ${RED}Result: SOME TESTS FAILED${NC}"
    elif [ $total_passed -gt 0 ]; then
        echo -e "  ${GREEN}Result: ALL TESTS PASSED ($total_passed total)${NC}"
    else
        echo -e "  ${YELLOW}Result: ALL TESTS SKIPPED${NC}"
    fi
    echo ""
    echo "  Screenshots: ${SCREENSHOT_DIR}/"
    echo -e "${BOLD}================================================================${NC}"
    echo ""
}

# ============================================================================
# Main execution
# ============================================================================
main() {
    echo -e "\n${BOLD}${GREEN}================================================================${NC}"
    echo -e "${BOLD}${GREEN}  OpenTranscribe Auth E2E Test Suite${NC}"
    echo -e "${BOLD}${GREEN}================================================================${NC}"
    echo ""
    echo -e "  Phases:"
    [ "$SKIP_AUTH_BUTTONS" = false ] && echo "    1. Auth Buttons & Local Login" || echo -e "    ${YELLOW}1. Auth Buttons (SKIP)${NC}"
    [ "$SKIP_LDAP" = false ] && echo "    2. LDAP/AD & Keycloak/OIDC" || echo -e "    ${YELLOW}2. LDAP/Keycloak (SKIP)${NC}"
    [ "$SKIP_PKI" = false ] && echo "    3. PKI/X.509 Certificates" || echo -e "    ${YELLOW}3. PKI (SKIP)${NC}"
    [ "$SKIP_MFA" = false ] && echo "    4. MFA/TOTP Authentication" || echo -e "    ${YELLOW}4. MFA (SKIP)${NC}"
    [ "$HEADED" = true ] && echo -e "\n  Mode: ${CYAN}Headed (DISPLAY=$DISPLAY_VAL)${NC}" || echo -e "\n  Mode: Headless"
    echo ""

    check_prerequisites
    refuse_on_host_churn "$ST_PROJECT"

    # Phase 1
    if [ "$SKIP_AUTH_BUTTONS" = false ]; then
        phase_1_auth_buttons
    fi

    # Phase 2
    if [ "$SKIP_LDAP" = false ]; then
        # Again: phase 1 takes minutes, and churn that starts after the first check breaks phase 2.
        refuse_on_host_churn "$ST_PROJECT"
        phase_2_ldap_keycloak
    fi

    # Phase 3
    if [ "$SKIP_PKI" = false ]; then
        phase_3_pki
    fi

    # Phase 4
    if [ "$SKIP_MFA" = false ]; then
        phase_4_mfa
    fi

    # Summary is printed by cleanup_on_exit trap
    # Determine exit code
    local any_failed=false
    for phase in auth_buttons ldap_keycloak pki mfa; do
        local result_var="RESULT_${phase}"
        local result="${!result_var}"
        if [ "$result" != "0" ] && [ "$result" != "SKIP" ]; then
            any_failed=true
        fi
    done

    if [ "$any_failed" = true ]; then
        exit 1
    fi
    exit 0
}

main "$@"
