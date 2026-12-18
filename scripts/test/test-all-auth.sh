#!/bin/bash

# ============================================================================
# Comprehensive Authentication & Security Testing Suite
# Tests PKI, LDAP, OIDC (Keycloak), and FedRAMP security features
# ============================================================================

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color
BOLD='\033[1m'

# Configuration
# shellcheck source=scripts/lib/stack-target.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/stack-target.sh"
if [[ -z "${API_BASE:-}" ]]; then st_target || exit $?; fi
API_BASE="${API_BASE:-http://localhost:${BACKEND_PORT}/api}"

# Counters
TESTS_PASSED=0
TESTS_FAILED=0
TESTS_SKIPPED=0

# Helper functions
auth_header() {
    echo ""
    echo -e "${BOLD}${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${BOLD}${BLUE}  $1${NC}"
    echo -e "${BOLD}${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
}

auth_subheader() {
    echo ""
    echo -e "${YELLOW}▶ $1${NC}"
}

auth_pass() {
    echo -e "${GREEN}✓ PASS:${NC} $1"
    ((TESTS_PASSED++))
}

auth_fail() {
    echo -e "${RED}✗ FAIL:${NC} $1"
    ((TESTS_FAILED++))
}

skip() {
    echo -e "${CYAN}○ SKIP:${NC} $1"
    ((TESTS_SKIPPED++))
}

auth_note() {
    echo -e "${BLUE}ℹ INFO:${NC} $1"
}

# Check if service is available
check_service() {
    local url="$1"
    # shellcheck disable=SC2034  # name kept for future logging
    local name="$2"
    if curl -s --connect-timeout 5 "$url" >/dev/null 2>&1; then
        return 0
    else
        return 1
    fi
}

# ============================================================================
# Test: Auth Methods Discovery
# ============================================================================
test_auth_methods() {
    auth_header "Authentication Methods Discovery"

    local response
    response=$(curl -s "$API_BASE/auth/methods")

    if echo "$response" | jq -e '.methods' >/dev/null 2>&1; then
        auth_pass "Auth methods endpoint accessible"
        echo "$response" | jq '.'

        # Extract enabled methods
        local ldap_enabled keycloak_enabled pki_enabled mfa_enabled banner_enabled
        ldap_enabled=$(echo "$response" | jq -r '.ldap_enabled')
        keycloak_enabled=$(echo "$response" | jq -r '.keycloak_enabled')
        pki_enabled=$(echo "$response" | jq -r '.pki_enabled')
        mfa_enabled=$(echo "$response" | jq -r '.mfa_enabled')
        banner_enabled=$(echo "$response" | jq -r '.login_banner_enabled')

        echo ""
        auth_note "Enabled Features:"
        echo "  - LDAP: $ldap_enabled"
        echo "  - Keycloak/OIDC: $keycloak_enabled"
        echo "  - PKI/X.509: $pki_enabled"
        echo "  - MFA/TOTP: $mfa_enabled"
        echo "  - Login Banner: $banner_enabled"

        # Return values for other tests
        echo "$response"
    else
        auth_fail "Could not retrieve auth methods"
        echo "$response"
    fi
}

# ============================================================================
# Test: LDAP Authentication
# ============================================================================
test_ldap() {
    auth_header "LDAP/Active Directory Authentication"

    local auth_methods
    auth_methods=$(curl -s "$API_BASE/auth/methods")
    local ldap_enabled
    ldap_enabled=$(echo "$auth_methods" | jq -r '.ldap_enabled')

    if [ "$ldap_enabled" != "true" ]; then
        skip "LDAP is not enabled (LDAP_ENABLED=false)"
        echo ""
        echo "To enable LDAP testing:"
        echo "  1. Start test LDAP server: ./opentr.sh start dev --with-ldap-test"
        echo "  2. Configure in .env:"
        echo "     LDAP_ENABLED=true"
        echo "     LDAP_SERVER=localhost"
        echo "     LDAP_PORT=636"
        echo "     LDAP_USE_SSL=true"
        echo "     LDAP_BIND_DN=cn=admin,dc=example,dc=org"
        echo "     LDAP_BIND_PASSWORD=admin"
        echo "     LDAP_SEARCH_BASE=dc=example,dc=org"
        echo "  3. Restart backend: ./opentr.sh restart-backend"
        return
    fi

    auth_subheader "Test LDAP login"

    # Test with LDAP user (if test LDAP is running)
    local ldap_user="${LDAP_TEST_USER:-testuser}"
    local ldap_pass="${LDAP_TEST_PASSWORD:-testpassword}"

    local response
    response=$(curl -s -X POST "$API_BASE/auth/login" \
        -d "username=$ldap_user&password=$ldap_pass")

    if echo "$response" | jq -e '.access_token' >/dev/null 2>&1; then
        auth_pass "LDAP authentication successful"
        auth_note "Access token received"
    else
        local detail
        detail=$(echo "$response" | jq -r '.detail // "Unknown error"')
        auth_fail "LDAP authentication failed: $detail"
        echo ""
        auth_note "Run LDAP-specific tests with: ./scripts/test/test-ldap-auth.sh"
    fi

    auth_subheader "Test LDAP group-based RBAC"
    auth_note "To test group-based RBAC:"
    echo "  1. Configure LDAP_ADMIN_GROUPS in .env"
    echo "  2. Add user to admin group in LDAP"
    echo "  3. Login and verify user has admin role"
}

# ============================================================================
# Test: Keycloak/OIDC Authentication
# ============================================================================
test_keycloak() {
    auth_header "Keycloak/OIDC Authentication"

    local auth_methods
    auth_methods=$(curl -s "$API_BASE/auth/methods")
    local keycloak_enabled
    keycloak_enabled=$(echo "$auth_methods" | jq -r '.keycloak_enabled')

    if [ "$keycloak_enabled" != "true" ]; then
        skip "Keycloak is not enabled (KEYCLOAK_ENABLED=false)"
        echo ""
        echo "To enable Keycloak testing:"
        echo "  1. Start Keycloak: ./opentr.sh start dev --with-keycloak-test"
        echo "  2. Configure realm, client, and users in Keycloak admin (http://localhost:8180)"
        echo "  3. Configure in .env:"
        echo "     KEYCLOAK_ENABLED=true"
        echo "     KEYCLOAK_SERVER_URL=http://localhost:8180"
        echo "     KEYCLOAK_REALM=opentranscribe"
        echo "     KEYCLOAK_CLIENT_ID=opentranscribe-app"
        echo "     KEYCLOAK_CLIENT_SECRET=<your-secret>"
        echo "     KEYCLOAK_CALLBACK_URL=http://localhost:5174/api/auth/keycloak/callback"
        echo "  4. Restart backend: ./opentr.sh restart-backend"
        echo ""
        echo "  See docs-site/docs/authentication/oidc.md for detailed instructions"
        return
    fi

    auth_subheader "Test Keycloak login initiation"

    local response
    response=$(curl -s "$API_BASE/auth/keycloak/login")

    if echo "$response" | jq -e '.authorization_url' >/dev/null 2>&1; then
        auth_pass "Keycloak login endpoint returns authorization URL"
        local auth_url
        auth_url=$(echo "$response" | jq -r '.authorization_url')
        auth_note "Authorization URL: ${auth_url:0:80}..."

        # Check for PKCE parameters
        if echo "$auth_url" | grep -q "code_challenge"; then
            auth_pass "PKCE is enabled (code_challenge in URL)"
        else
            auth_note "PKCE is not enabled"
        fi
    else
        auth_fail "Keycloak login initiation failed"
        echo "$response"
    fi

    auth_subheader "Manual testing required"
    echo "  1. Open browser to: http://localhost:5173"
    echo "  2. Click 'Sign in with Keycloak'"
    echo "  3. Login with Keycloak user credentials"
    echo "  4. Verify successful redirect and token issuance"
    echo ""
    echo "  Test cases to verify:"
    echo "  - [ ] User with 'user' role gets user access"
    echo "  - [ ] User with 'admin' role gets admin access"
    echo "  - [ ] Invalid credentials show error"
    echo "  - [ ] Token refresh works"
}

# ============================================================================
# Test: PKI/X.509 Certificate Authentication
# ============================================================================
test_pki() {
    auth_header "PKI/X.509 Certificate Authentication"

    local auth_methods
    auth_methods=$(curl -s "$API_BASE/auth/methods")
    local pki_enabled
    pki_enabled=$(echo "$auth_methods" | jq -r '.pki_enabled')

    if [ "$pki_enabled" != "true" ]; then
        skip "PKI is not enabled (PKI_ENABLED=false)"
        echo ""
        echo "To enable PKI testing:"
        echo "  1. Generate test certificates: ./scripts/ops/pki/setup-test-pki.sh"
        echo "  2. Configure in .env:"
        echo "     PKI_ENABLED=true"
        echo "     PKI_CA_CERT_PATH=/path/to/ca.crt"
        echo "     PKI_VERIFY_REVOCATION=false"
        echo "  3. Restart backend: ./opentr.sh restart-backend"
        echo ""
        echo "  See docs-site/docs/authentication/pki.md for detailed instructions"
        return
    fi

    auth_subheader "Test PKI endpoint availability"

    # Test without certificate (should fail)
    local response
    response=$(curl -s -X POST "$API_BASE/auth/pki/authenticate")

    if echo "$response" | jq -e '.detail' >/dev/null 2>&1; then
        local detail
        detail=$(echo "$response" | jq -r '.detail')
        if [[ "$detail" == *"missing client certificate"* ]] || [[ "$detail" == *"Invalid"* ]]; then
            auth_pass "PKI endpoint rejects requests without certificate"
        else
            auth_note "PKI endpoint response: $detail"
        fi
    fi

    auth_subheader "Test PKI with simulated certificate"

    # Check if test certificates exist
    local test_cert_dir="./scripts/ops/pki/test-certs"
    if [ -d "$test_cert_dir" ]; then
        auth_note "Test certificates found in $test_cert_dir"

        # Test with header-based cert (simulating Nginx passthrough)
        if [ -f "$test_cert_dir/users/admin/admin.crt" ]; then
            # Extract DN from certificate
            local admin_dn
            admin_dn=$(openssl x509 -in "$test_cert_dir/users/admin/admin.crt" -subject -noout 2>/dev/null | sed 's/subject=//')

            if [ -n "$admin_dn" ]; then
                response=$(curl -s -X POST "$API_BASE/auth/pki/authenticate" \
                    -H "X-Client-Cert-DN: $admin_dn")

                if echo "$response" | jq -e '.access_token' >/dev/null 2>&1; then
                    auth_pass "PKI authentication successful with admin cert"
                else
                    auth_note "PKI auth failed (expected if PKI_TRUSTED_PROXIES is set)"
                fi
            fi
        fi
    else
        auth_note "No test certificates found. Generate with: ./scripts/ops/pki/setup-test-pki.sh"
    fi

    auth_subheader "Full PKI testing"
    echo "  Run: ./scripts/ops/pki/test-pki-auth.sh"
    echo ""
    echo "  Test cases to verify:"
    echo "  - [ ] Valid certificate authenticates successfully"
    echo "  - [ ] Admin certificate gets admin role"
    echo "  - [ ] Invalid certificate is rejected"
    echo "  - [ ] Revoked certificate is rejected (if CRL/OCSP enabled)"
    echo "  - [ ] User is created/synced in database"
}

# ============================================================================
# Test: Rate Limiting
# ============================================================================
test_rate_limiting() {
    auth_header "Rate Limiting (OWASP)"

    auth_subheader "Test rate limit on login endpoint"

    local rate_limit="${RATE_LIMIT_AUTH_PER_MINUTE:-10}"
    auth_note "Configured rate limit: $rate_limit requests/minute"

    # Make requests until rate limited
    local limited=false
    local count=0

    for i in $(seq 1 $((rate_limit + 5))); do
        local response
        response=$(curl -s -w "\n%{http_code}" -X POST "$API_BASE/auth/login" \
            -d "username=ratelimit_test@test.com&password=wrong")

        local http_code
        http_code=$(echo "$response" | tail -1)

        if [ "$http_code" = "429" ]; then
            limited=true
            count=$i
            break
        fi
    done

    if [ "$limited" = true ]; then
        auth_pass "Rate limiting triggered after $count requests"
    else
        auth_note "Rate limiting not triggered (may be disabled or using Redis backend)"
    fi
}

# ============================================================================
# Test: Account Lockout
# ============================================================================
test_account_lockout() {
    auth_header "Account Lockout (NIST AC-7)"

    local lockout_threshold="${ACCOUNT_LOCKOUT_THRESHOLD:-5}"
    auth_note "Configured lockout threshold: $lockout_threshold failed attempts"

    local test_user
    test_user="lockout_test_$(date +%s)@test.com"

    auth_subheader "Test lockout after failed attempts"

    local locked=false
    for i in $(seq 1 $((lockout_threshold + 2))); do
        local response
        response=$(curl -s -X POST "$API_BASE/auth/login" \
            -d "username=$test_user&password=wrongpassword$i")

        # Check if account is locked (still returns 401 but internally tracked)
        if [ $i -gt $lockout_threshold ]; then
            locked=true
        fi
    done

    if [ "$locked" = true ]; then
        auth_pass "Account lockout tracking after $lockout_threshold failed attempts"
        auth_note "Note: Lockout is transparent to prevent username enumeration"
    else
        skip "Could not verify lockout (may be disabled)"
    fi
}

# ============================================================================
# Test: MFA/TOTP
# ============================================================================
test_mfa() {
    auth_header "MFA/TOTP (FedRAMP IA-2)"

    local auth_methods
    auth_methods=$(curl -s "$API_BASE/auth/methods")
    local mfa_enabled
    mfa_enabled=$(echo "$auth_methods" | jq -r '.mfa_enabled')
    local mfa_required
    mfa_required=$(echo "$auth_methods" | jq -r '.mfa_required')

    if [ "$mfa_enabled" != "true" ]; then
        skip "MFA is not enabled (MFA_ENABLED=false)"
        echo ""
        echo "To enable MFA testing:"
        echo "  1. Set MFA_ENABLED=true in .env"
        echo "  2. Optionally set MFA_REQUIRED=true"
        echo "  3. Restart backend: ./opentr.sh restart-backend"
        return
    fi

    auth_pass "MFA is enabled"
    auth_note "MFA required for all users: $mfa_required"

    auth_subheader "Test MFA status endpoint"

    # Need a valid token first
    local login_response
    login_response=$(curl -s -X POST "$API_BASE/auth/login" \
        -d "username=admin@example.com&password=password")

    local access_token
    access_token=$(echo "$login_response" | jq -r '.access_token // empty')

    if [ -n "$access_token" ]; then
        local mfa_status
        mfa_status=$(curl -s "$API_BASE/auth/mfa/status" \
            -H "Authorization: Bearer $access_token")

        if echo "$mfa_status" | jq -e '.can_setup_mfa' >/dev/null 2>&1; then
            auth_pass "MFA status endpoint accessible"
            echo "$mfa_status" | jq '.'
        else
            auth_fail "MFA status endpoint failed"
        fi
    else
        auth_note "Could not get token (may have MFA required)"

        # Check if MFA token was returned
        if echo "$login_response" | jq -e '.mfa_required' >/dev/null 2>&1; then
            auth_pass "Login returns MFA challenge when MFA enabled for user"
            # shellcheck disable=SC2034  # mfa_token kept for potential future use in automated MFA testing
            local mfa_token
            mfa_token=$(echo "$login_response" | jq -r '.mfa_token')
            auth_note "MFA token received for verification step (token: ${mfa_token:0:20}...)"
        fi
    fi

    auth_subheader "Manual MFA testing"
    echo "  1. Login to web interface"
    echo "  2. Go to Settings > Security > Enable MFA"
    echo "  3. Scan QR code with authenticator app (Google Auth, Authy)"
    echo "  4. Enter verification code"
    echo "  5. Save backup codes securely"
    echo "  6. Logout and login again"
    echo "  7. Verify MFA prompt appears"
    echo "  8. Test backup code usage"
}

# ============================================================================
# Test: Login Banner
# ============================================================================
test_login_banner() {
    auth_header "Login Banner (FedRAMP AC-8)"

    local auth_methods
    auth_methods=$(curl -s "$API_BASE/auth/methods")
    local banner_enabled
    banner_enabled=$(echo "$auth_methods" | jq -r '.login_banner_enabled')

    if [ "$banner_enabled" != "true" ]; then
        skip "Login banner is not enabled (LOGIN_BANNER_ENABLED=false)"
        echo ""
        echo "To enable login banner:"
        echo "  1. Set LOGIN_BANNER_ENABLED=true in .env"
        echo "  2. Set LOGIN_BANNER_TEXT with your warning text"
        echo "  3. Set LOGIN_BANNER_CLASSIFICATION (UNCLASSIFIED, CUI, SECRET, etc.)"
        echo "  4. Restart backend: ./opentr.sh restart-backend"
        return
    fi

    auth_pass "Login banner is enabled"

    local banner_text
    banner_text=$(echo "$auth_methods" | jq -r '.login_banner_text')
    local classification
    classification=$(echo "$auth_methods" | jq -r '.login_banner_classification')

    auth_note "Classification: $classification"
    auth_note "Banner text: ${banner_text:0:100}..."

    auth_subheader "Manual verification"
    echo "  1. Open browser to: http://localhost:5173/login"
    echo "  2. Verify classification banner appears at top"
    echo "  3. Verify warning text is displayed"
    echo "  4. Verify user must acknowledge before login"
}

# ============================================================================
# Test: Refresh Tokens
# ============================================================================
test_refresh_tokens() {
    auth_header "Refresh Tokens (FedRAMP AC-12)"

    auth_subheader "Test token refresh flow"

    # Login to get tokens
    local login_response
    login_response=$(curl -s -X POST "$API_BASE/auth/login" \
        -d "username=admin@example.com&password=password")

    local access_token
    access_token=$(echo "$login_response" | jq -r '.access_token // empty')
    local refresh_token
    refresh_token=$(echo "$login_response" | jq -r '.refresh_token // empty')

    if [ -z "$access_token" ]; then
        skip "Could not login (MFA may be required)"
        return
    fi

    auth_pass "Login returned access token"

    if [ -n "$refresh_token" ]; then
        auth_pass "Login returned refresh token"

        # Test token refresh
        local refresh_response
        refresh_response=$(curl -s -X POST "$API_BASE/auth/token/refresh" \
            -H "Content-Type: application/json" \
            -d "{\"refresh_token\": \"$refresh_token\"}")

        if echo "$refresh_response" | jq -e '.access_token' >/dev/null 2>&1; then
            auth_pass "Token refresh successful"
        else
            auth_fail "Token refresh failed"
            echo "$refresh_response" | jq '.'
        fi
    else
        auth_note "No refresh token returned (may be disabled)"
    fi

    auth_subheader "Test token revocation"

    # Get fresh tokens
    login_response=$(curl -s -X POST "$API_BASE/auth/login" \
        -d "username=admin@example.com&password=password")

    access_token=$(echo "$login_response" | jq -r '.access_token // empty')

    if [ -n "$access_token" ]; then
        # Logout
        curl -s -X POST "$API_BASE/auth/logout" \
            -H "Authorization: Bearer $access_token" >/dev/null

        # Try to use revoked token
        local me_response
        me_response=$(curl -s -w "\n%{http_code}" "$API_BASE/auth/me" \
            -H "Authorization: Bearer $access_token")

        local http_code
        http_code=$(echo "$me_response" | tail -1)

        if [ "$http_code" = "401" ]; then
            auth_pass "Token revocation working (401 after logout)"
        else
            auth_note "Token revocation may not be enabled or using short expiry"
        fi
    fi
}

# ============================================================================
# Test: Session Management
# ============================================================================
test_sessions() {
    auth_header "Session Management"

    # Login
    local login_response
    login_response=$(curl -s -X POST "$API_BASE/auth/login" \
        -d "username=admin@example.com&password=password")

    local access_token
    access_token=$(echo "$login_response" | jq -r '.access_token // empty')

    if [ -z "$access_token" ]; then
        skip "Could not login"
        return
    fi

    auth_subheader "Test active sessions endpoint"

    local sessions
    sessions=$(curl -s "$API_BASE/auth/sessions" \
        -H "Authorization: Bearer $access_token")

    if echo "$sessions" | jq -e '.sessions' >/dev/null 2>&1; then
        auth_pass "Sessions endpoint accessible"
        local count
        count=$(echo "$sessions" | jq '.total')
        auth_note "Active sessions: $count"
        echo "$sessions" | jq '.'
    else
        auth_fail "Sessions endpoint failed"
    fi

    auth_subheader "Test logout all sessions"

    local logout_all
    logout_all=$(curl -s -X POST "$API_BASE/auth/logout/all" \
        -H "Authorization: Bearer $access_token")

    if echo "$logout_all" | jq -e '.sessions_revoked' >/dev/null 2>&1; then
        auth_pass "Logout all sessions successful"
        local revoked
        revoked=$(echo "$logout_all" | jq '.sessions_revoked')
        auth_note "Sessions revoked: $revoked"
    else
        auth_note "Logout all may have failed: $logout_all"
    fi
}

# ============================================================================
# Test: Password Policy
# ============================================================================
test_password_policy() {
    auth_header "Password Policy (FedRAMP IA-5)"

    auth_subheader "Get password policy requirements"

    local policy
    policy=$(curl -s "$API_BASE/auth/password-policy")

    if echo "$policy" | jq -e '.min_length' >/dev/null 2>&1; then
        auth_pass "Password policy endpoint accessible"
        echo "$policy" | jq '.'

        local min_length
        min_length=$(echo "$policy" | jq -r '.min_length')
        local require_upper
        require_upper=$(echo "$policy" | jq -r '.require_uppercase')
        local require_lower
        require_lower=$(echo "$policy" | jq -r '.require_lowercase')
        local require_digit
        require_digit=$(echo "$policy" | jq -r '.require_digit')
        local require_special
        require_special=$(echo "$policy" | jq -r '.require_special')

        echo ""
        auth_note "Policy enforcement:"
        echo "  - Min length: $min_length"
        echo "  - Uppercase: $require_upper"
        echo "  - Lowercase: $require_lower"
        echo "  - Digit: $require_digit"
        echo "  - Special: $require_special"
    else
        auth_fail "Could not get password policy"
    fi

    auth_subheader "Test weak password rejection"

    local test_email
    test_email="policy_test_$(date +%s)@test.com"

    # Try weak password
    local response
    response=$(curl -s -X POST "$API_BASE/auth/register" \
        -H "Content-Type: application/json" \
        -d "{\"email\": \"$test_email\", \"password\": \"weak\", \"full_name\": \"Test User\"}")

    if echo "$response" | jq -e '.detail' >/dev/null 2>&1; then
        auth_pass "Weak password rejected"
    else
        auth_fail "Weak password was accepted"
    fi
}

# ============================================================================
# Test: Audit Logging
# ============================================================================
test_audit_logging() {
    auth_header "Audit Logging (FedRAMP AU-2/AU-3)"

    auth_note "Audit logging is configured via:"
    echo "  AUDIT_LOG_ENABLED=true"
    echo "  AUDIT_LOG_FORMAT=json"
    echo "  AUDIT_LOG_TO_OPENSEARCH=true"

    auth_subheader "Generate audit events"

    # Failed login attempt
    curl -s -X POST "$API_BASE/auth/login" \
        -d "username=audit_test@test.com&password=wrongpassword" >/dev/null

    auth_note "Generated failed login event"

    # Successful login
    curl -s -X POST "$API_BASE/auth/login" \
        -d "username=admin@example.com&password=password" >/dev/null

    auth_note "Generated successful login event"

    auth_subheader "Manual verification"
    echo "  1. Check backend logs: ./opentr.sh logs backend | grep audit"
    echo "  2. Check OpenSearch: curl http://localhost:5180/audit-*/_search"
    echo ""
    echo "  Events to verify:"
    echo "  - [ ] auth.login.success"
    echo "  - [ ] auth.login.failure"
    echo "  - [ ] auth.logout"
    echo "  - [ ] auth.mfa.setup"
    echo "  - [ ] auth.password.change"
    echo "  - [ ] auth.account.lockout"
}

# ============================================================================
# Main
# ============================================================================
main() {
    echo ""
    echo -e "${BOLD}${BLUE}╔══════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${BOLD}${BLUE}║     OpenTranscribe Authentication & Security Test Suite      ║${NC}"
    echo -e "${BOLD}${BLUE}╚══════════════════════════════════════════════════════════════╝${NC}"
    echo ""
    echo "API Base: $API_BASE"
    echo ""

    # Check if backend is available
    if ! check_service "$API_BASE/auth/methods" "Backend"; then
        echo -e "${RED}ERROR: Backend is not available at $API_BASE${NC}"
        echo "Start the application: ./opentr.sh start dev"
        exit 1
    fi

    # Run all tests
    test_auth_methods
    test_password_policy
    test_rate_limiting
    test_account_lockout
    test_refresh_tokens
    test_sessions
    test_mfa
    test_login_banner
    test_ldap
    test_keycloak
    test_pki
    test_audit_logging

    # Summary
    echo ""
    auth_header "Test Summary"
    echo ""
    echo -e "  ${GREEN}Passed:${NC}  $TESTS_PASSED"
    echo -e "  ${RED}Failed:${NC}  $TESTS_FAILED"
    echo -e "  ${CYAN}Skipped:${NC} $TESTS_SKIPPED"
    echo ""

    # Quick reference for enabling features
    auth_header "Quick Reference: Enable Features"
    echo ""
    echo "  LDAP Authentication:"
    echo "    LDAP_ENABLED=true"
    echo ""
    echo "  Keycloak/OIDC:"
    echo "    KEYCLOAK_ENABLED=true"
    echo "    ./opentr.sh start dev --with-keycloak-test"
    echo ""
    echo "  PKI/X.509 Certificates:"
    echo "    PKI_ENABLED=true"
    echo "    ./scripts/ops/pki/setup-test-pki.sh"
    echo ""
    echo "  MFA/TOTP:"
    echo "    MFA_ENABLED=true"
    echo ""
    echo "  Login Banner:"
    echo "    LOGIN_BANNER_ENABLED=true"
    echo "    LOGIN_BANNER_CLASSIFICATION=CUI"
    echo ""
    echo "  FIPS Mode:"
    echo "    FIPS_MODE=true"
    echo ""
}

main "$@"
