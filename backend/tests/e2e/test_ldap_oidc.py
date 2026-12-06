"""
LDAP/Active Directory and Keycloak/OIDC E2E Tests

Automated tests that:
1. Spin up LLDAP and Keycloak containers if not already running
2. Create test users and groups via their APIs
3. Configure LDAP and Keycloak settings through the frontend admin UI
4. Test login flows for LDAP and Keycloak users
5. Verify role-based access (admin vs regular user)

Prerequisites:
    - Dev environment running: ./opentr.sh start dev
    - Docker network: transcribe-app_default must exist
    - ldappasswd CLI available (ldap-utils package)

Run:
    # Headless (fast)
    RUN_AUTH_E2E=true pytest backend/tests/e2e/test_ldap_oidc.py -v

    # With visible browser on XRDP (watch the tests)
    RUN_AUTH_E2E=true DISPLAY=:13 pytest backend/tests/e2e/test_ldap_oidc.py -v --headed

    # Just LDAP tests
    RUN_AUTH_E2E=true pytest backend/tests/e2e/test_ldap_oidc.py -v -k ldap

    # Just Keycloak tests
    RUN_AUTH_E2E=true pytest backend/tests/e2e/test_ldap_oidc.py -v -k oidc
"""

import json
import os
import re
import socket
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import cast

import pytest
from idp_overlay import start_overlay
from idp_overlay import stop_overlay
from ldap_fixture_users import LDAP_ADMIN
from ldap_fixture_users import LDAP_NEGATIVE
from ldap_fixture_users import LDAP_REGULAR
from ldap_fixture_users import LLDAP_ADMIN_PASSWORD
from ldap_fixture_users import LLDAP_ADMIN_USER
from ldap_fixture_users import LLDAP_BASE_DN
from ldap_fixture_users import LLDAP_BIND_DN
from playwright.sync_api import Page
from playwright.sync_api import expect

from tests.env_gate import gate_enabled

# Skip entire module unless explicitly enabled
pytestmark = [
    pytest.mark.skipif(
        not gate_enabled("RUN_AUTH_E2E"),
        reason="Auth E2E tests require RUN_AUTH_E2E=true, LLDAP/Keycloak containers, and dev env running",
    ),
    # A fresh stack opens the first-run wizard over every admin page; complete it first.
    pytest.mark.usefixtures("first_run_wizard_completed"),
]

# URLs
# The app's own frontend/backend URLs come from the `base_url` / `backend_url` fixtures in
# tests/e2e/conftest.py rather than module-level constants: a constant is evaluated at import
# time, so it can never see `--base-url` / `--backend-url` and a run aimed at an isolated stack
# silently drove the LIVE stack instead (issue #431). The IdP URLs below are host-published
# ports: `./scripts/e2e/run-e2e.sh --fresh <name>` exports them with the stack's port offset.
LLDAP_URL = os.environ.get("LLDAP_URL", "http://localhost:17170")
LLDAP_LDAP_PORT = int(os.environ.get("LLDAP_LDAP_PORT", "3890"))
# What the BACKEND (inside the compose network) uses. The backend refuses plaintext binds and
# verifies the certificate, so it talks LDAPS to the overlay's network alias, trusting the test
# CA that docker-compose.ldap-test-trust.yml mounts. These are container-side values, so a
# --fresh --port-offset stack uses the same ones; only the host-published ports move.
LLDAP_BACKEND_HOST = "lldap-test"
LLDAPS_BACKEND_PORT = 6360
LLDAP_BACKEND_CA_FILE = "/etc/opentranscribe/ldap-test-ca.crt"
LLDAP_TEST_CERT_SCRIPT = "scripts/pki/issue-test-server-cert.sh"
LLDAP_TEST_CERT_SANS = ("DNS:lldap-test", "DNS:lldap", "DNS:localhost", "IP:127.0.0.1")
KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "http://localhost:8180")
KEYCLOAK_PORT = urllib.parse.urlsplit(KEYCLOAK_URL).port or 8180
# What the BACKEND uses: the compose service name, which resolves inside every project's
# network (a container name embeds one project's name and exists only there).
KEYCLOAK_INTERNAL_URL = os.environ.get("KEYCLOAK_INTERNAL_URL", "http://keycloak:8080")

# Admin credentials for the app itself (local super_admin)
APP_ADMIN_EMAIL = "admin@example.com"
APP_ADMIN_PASSWORD = "password"

# LLDAP admin + fixture-account credentials come from ldap_fixture_users, which
# scripts/lib/dev-test-overlays.sh ALSO reads when it seeds the accounts before pytest starts.
# They used to be declared here and again in test_auth_buttons.py and again in that shell
# script, with two different passwords for ldap-admin; whichever ran last won, the loser's bind
# fell through to local auth, and the failures piled into ldap-admin's progressive lockout
# bucket. See ldap_fixture_users.py's docstring.
LDAP_ADMIN_USER = LDAP_ADMIN.uid
LDAP_ADMIN_EMAIL = LDAP_ADMIN.email
LDAP_ADMIN_PASSWORD = LDAP_ADMIN.password

LDAP_REGULAR_USER = LDAP_REGULAR.uid
LDAP_REGULAR_EMAIL = LDAP_REGULAR.email
LDAP_REGULAR_PASSWORD = LDAP_REGULAR.password

# A real LLDAP account that is NEVER logged in successfully, reserved for the
# wrong-password test. Rejecting a bad bind for a user that exists is a different branch
# from rejecting an unknown user, so the coverage has to keep a real account — but
# pointing it at ldap-admin fed failures into that account's lockout bucket
# (canonical_identifier resolves an ldap_uid to the local account's email), and lockout is
# progressive. Because this uid never authenticates successfully, the app never provisions
# a local User for it, so its bucket belongs to no account and locking it costs nothing.
LDAP_NEGATIVE_USER = LDAP_NEGATIVE.uid
LDAP_NEGATIVE_EMAIL = LDAP_NEGATIVE.email
LDAP_NEGATIVE_PASSWORD = LDAP_NEGATIVE.password

KC_ADMIN_USER = "kc-admin"
KC_ADMIN_EMAIL = "kc-admin@example.com"
KC_ADMIN_PASSWORD = "KcAdmin123"

KC_REGULAR_USER = "kc-user"
KC_REGULAR_EMAIL = "kc-user@example.com"
KC_REGULAR_PASSWORD = "KcUser123"

# Keycloak client config
KC_REALM = "opentranscribe"
KC_CLIENT_ID = "opentranscribe-app"
KC_CLIENT_SECRET = "opentranscribe-secret"

#: How long a hop through the IdP may take. Each of these was a bare `15000` beside a
#: `try/except Exception` that converted the timeout into a skip or a `pass`, so the number
#: never had to be right — it only had to expire. Now that expiring FAILS the test, the
#: budget is named and stated once.
#:
#: `OIDC_REDIRECT_MS` covers login page -> `/api/auth/oidc/login` -> `window.location` ->
#: Keycloak's authorize endpoint. `OIDC_CALLBACK_MS` covers Keycloak's credential POST ->
#: `/api/auth/oidc/callback` (a server-side token exchange plus a JIT user provision) ->
#: back into the SPA, so it is the larger of the two.
OIDC_REDIRECT_MS = 15_000
OIDC_CALLBACK_MS = 30_000


# ---------------------------------------------------------------------------
# Infrastructure helpers
# ---------------------------------------------------------------------------


def _is_port_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.close()
        return True
    except (TimeoutError, OSError):
        return False


def _keycloak_ready() -> bool:
    """True once the master realm answers: the port opens well before the realm is served."""
    try:
        with urllib.request.urlopen(
            f"{KEYCLOAK_URL}/realms/master/.well-known/openid-configuration", timeout=5
        ) as resp:
            return bool(resp.status == 200)
    except OSError:
        return False


def _wait_keycloak_ready(timeout_s: float = 180.0) -> None:
    """Poll Keycloak readiness with a bounded deadline (management port 9000 is not published)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _keycloak_ready():
            return
        # Kept (issue #431): poll interval between readiness probes, no page involved.
        time.sleep(2)
    pytest.fail(f"Keycloak not ready within {timeout_s:.0f}s")


def _lldap_graphql(query: str, token: str) -> dict:
    """Execute a GraphQL query against LLDAP."""
    data = json.dumps({"query": query}).encode()
    req = urllib.request.Request(
        f"{LLDAP_URL}/api/graphql",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    resp = urllib.request.urlopen(req)
    return cast(dict, json.loads(resp.read()))


def _lldap_get_token() -> str:
    """Get LLDAP admin JWT token."""
    data = json.dumps(
        {
            "username": LLDAP_ADMIN_USER,
            "password": LLDAP_ADMIN_PASSWORD,
        }
    ).encode()
    req = urllib.request.Request(
        f"{LLDAP_URL}/auth/simple/login",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    resp = urllib.request.urlopen(req)
    result = cast(dict, json.loads(resp.read()))
    return cast(str, result["token"])


def _app_oidc_enabled(backend_url: str) -> bool:
    """Does the APP advertise OIDC as an enabled auth method right now?

    ``GET /api/auth/methods`` is unauthenticated and reports the deployment's auth topology,
    which is the exact precondition the OIDC login tests need: the SSO button only renders
    when this says ``oidc_enabled``. Asking it turns "the button isn't there" from an
    untriageable skip into a two-way decision — configuration absent (skip, with the reason)
    versus configuration present and the button missing anyway (a real regression, fail).
    """
    with urllib.request.urlopen(f"{backend_url}/api/auth/methods", timeout=10) as resp:
        payload = cast(dict, json.loads(resp.read()))
    return bool(payload.get("oidc_enabled"))


def _start_oidc_login(page: Page, backend_url: str) -> None:
    """Click the SSO button and assert the browser lands on Keycloak.

    Every OIDC login test below opened with the same three-step preamble, and each step
    swallowed its own failure: an absent button skipped with "not visible", and a redirect
    that never happened was caught as a bare ``except Exception`` and turned into either a
    skip or a ``pass``. Both are the "reports success without testing anything" shape — with
    the module's autouse ``ensure_keycloak_running`` fixture already asserting the IdP is up
    and the realm/client/users exist, a missing redirect can only be a defect in the app's
    OIDC configuration or its authorize-URL construction, which is what these tests are for.

    The one genuine environmental precondition — the app not having OIDC turned on — is now
    checked explicitly and narrowly against ``/api/auth/methods`` instead of being inferred
    from an exception.
    """
    if not _app_oidc_enabled(backend_url):
        pytest.skip(
            "App reports oidc_enabled=false at /api/auth/methods — start the IdP overlay "
            "(./opentr.sh start dev --with-keycloak-test) and let "
            "TestOIDCConfiguration::test_configure_oidc_settings run first"
        )

    kc_button = page.locator("button.oidc-button")
    # OIDC is enabled server-side, so the button is a contract, not a maybe.
    expect(kc_button).to_be_visible(timeout=OIDC_REDIRECT_MS)
    kc_button.click()

    # Failing here means the app did not send the browser to the IdP. That is the
    # regression these tests exist to catch; it must not degrade to a skip.
    expect(page).to_have_url(re.compile(r"/realms/"), timeout=OIDC_REDIRECT_MS)


def _keycloak_admin_token() -> str:
    """Get Keycloak admin access token."""
    data = "grant_type=password&client_id=admin-cli&username=admin&password=admin"
    req = urllib.request.Request(
        f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
        data=data.encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    resp = urllib.request.urlopen(req)
    result = cast(dict, json.loads(resp.read()))
    return cast(str, result["access_token"])


def _keycloak_api(method: str, path: str, token: str, body: dict | list | None = None) -> int:
    """Make a Keycloak admin API request. Returns HTTP status code."""
    url = f"{KEYCLOAK_URL}/admin/realms/{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        resp = urllib.request.urlopen(req)
        status_code: int = resp.status
        return status_code
    except urllib.error.HTTPError as e:
        error_code: int = e.code
        return error_code


def _keycloak_api_get(path: str, token: str) -> dict | list:
    """Make a Keycloak admin GET request. Returns JSON."""
    url = f"{KEYCLOAK_URL}/admin/realms/{path}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    resp = urllib.request.urlopen(req)
    return cast(dict | list, json.loads(resp.read()))


# ---------------------------------------------------------------------------
# Session-scoped fixtures: start containers, create users
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def ensure_lldap_running(request):
    """Ensure LLDAP container is running and has test users."""
    project_root = Path(__file__).resolve().parents[3]

    # The overlay bind-mounts a server certificate, and compose would create a missing source
    # as an empty directory. opentr.sh issues it for stack starts; do the same (idempotent) for
    # the standalone start below.
    if not _is_port_open("localhost", LLDAP_LDAP_PORT):
        subprocess.run(
            [str(project_root / LLDAP_TEST_CERT_SCRIPT), "ldap-test", *LLDAP_TEST_CERT_SANS],
            check=True,
            capture_output=True,
            text=True,
        )

    # Started here only when nothing is listening; the handle remembers whether this fixture
    # is what brought it up so teardown puts back exactly that (see idp_overlay).
    handle = start_overlay(
        "docker-compose.ldap-test.yml",
        (),
        cwd=project_root,
        port=LLDAP_LDAP_PORT,
        is_open=_is_port_open,
    )
    # Registered BEFORE the readiness wait so a failed start is undone too. A no-op when the
    # port was already open: the stack owns that overlay and its teardown.
    request.addfinalizer(lambda: stop_overlay(handle))
    if handle.started_by_test:
        # Wait for LLDAP to be ready
        for _ in range(20):
            if _is_port_open("localhost", LLDAP_LDAP_PORT):
                break
            # Kept (issue #431): polling a container's TCP port from a session fixture with
            # no Playwright page — no locator exists to wait on.
            time.sleep(1)
        else:
            pytest.fail("LLDAP failed to start within 20 seconds")

    # Create test users and groups via GraphQL
    token = _lldap_get_token()

    # Create groups (ignore errors if they exist)
    for group_name in ["Admins", "Users"]:
        try:
            _lldap_graphql(
                f'mutation {{ createGroup(name: "{group_name}") {{ id }} }}',
                token,
            )
        except Exception:
            pass

    # Create users (ignore errors if they exist)
    for uid, email, name in [
        (LDAP_ADMIN_USER, LDAP_ADMIN_EMAIL, "LDAP Admin"),
        (LDAP_REGULAR_USER, LDAP_REGULAR_EMAIL, "LDAP Regular User"),
        (LDAP_NEGATIVE_USER, LDAP_NEGATIVE_EMAIL, "LDAP Negative Fixture"),
    ]:
        try:
            _lldap_graphql(
                f'mutation {{ createUser(user: {{id: "{uid}", email: "{email}", displayName: "{name}"}}) {{ id }} }}',
                token,
            )
        except Exception:
            pass

    # Set passwords via ldappasswd
    for uid, pw in [
        (LDAP_ADMIN_USER, LDAP_ADMIN_PASSWORD),
        (LDAP_REGULAR_USER, LDAP_REGULAR_PASSWORD),
        (LDAP_NEGATIVE_USER, LDAP_NEGATIVE_PASSWORD),
    ]:
        subprocess.run(
            [
                "ldappasswd",
                "-H",
                f"ldap://localhost:{LLDAP_LDAP_PORT}",
                "-D",
                LLDAP_BIND_DN,
                "-w",
                LLDAP_ADMIN_PASSWORD,
                "-s",
                pw,
                f"uid={uid},ou=people,{LLDAP_BASE_DN}",
            ],
            check=True,
            capture_output=True,
        )

    # Get group IDs
    result = _lldap_graphql("{ groups { id displayName } }", token)
    group_ids = {g["displayName"]: g["id"] for g in result["data"]["groups"]}

    # Assign group memberships
    if "Admins" in group_ids and "Users" in group_ids:
        admin_gid = group_ids["Admins"]
        users_gid = group_ids["Users"]
        for uid, gids in [
            (LDAP_ADMIN_USER, [admin_gid, users_gid]),
            (LDAP_REGULAR_USER, [users_gid]),
        ]:
            for gid in gids:
                try:
                    _lldap_graphql(
                        f'mutation {{ addUserToGroup(userId: "{uid}", groupId: {gid}) {{ ok }} }}',
                        token,
                    )
                except Exception:
                    pass


@pytest.fixture(scope="session", autouse=True)
def ensure_keycloak_running(request, base_url: str, backend_url: str):
    """Ensure Keycloak container is running and has test realm/users."""
    project_root = Path(__file__).resolve().parents[3]

    handle = start_overlay(
        "docker-compose.keycloak.yml",
        ("keycloak",),
        cwd=project_root,
        port=KEYCLOAK_PORT,
        is_open=_is_port_open,
    )
    request.addfinalizer(lambda: stop_overlay(handle))
    if handle.started_by_test:
        _wait_keycloak_ready()

    token = _keycloak_admin_token()

    # Create realm
    _keycloak_api(
        "POST",
        "",
        token,
        {
            "realm": KC_REALM,
            "enabled": True,
            "loginWithEmailAllowed": True,
        },
    )

    # Create client
    _keycloak_api(
        "POST",
        f"{KC_REALM}/clients",
        token,
        {
            "clientId": KC_CLIENT_ID,
            "enabled": True,
            "publicClient": False,
            "secret": KC_CLIENT_SECRET,
            "redirectUris": [
                f"{base_url}/*",
                f"{backend_url}/*",
            ],
            "webOrigins": [base_url, backend_url],
            "directAccessGrantsEnabled": True,
            "standardFlowEnabled": True,
            "protocol": "openid-connect",
            "attributes": {"pkce.code.challenge.method": "S256"},
        },
    )

    # Create admin role
    _keycloak_api(
        "POST",
        f"{KC_REALM}/roles",
        token,
        {
            "name": "admin",
            "description": "Admin role",
        },
    )

    # Create users
    for username, email, first, last, pw in [
        (KC_ADMIN_USER, KC_ADMIN_EMAIL, "KC", "Admin", KC_ADMIN_PASSWORD),
        (KC_REGULAR_USER, KC_REGULAR_EMAIL, "KC", "User", KC_REGULAR_PASSWORD),
    ]:
        _keycloak_api(
            "POST",
            f"{KC_REALM}/users",
            token,
            {
                "username": username,
                "email": email,
                "firstName": first,
                "lastName": last,
                "enabled": True,
                "emailVerified": True,
                "credentials": [{"type": "password", "value": pw, "temporary": False}],
            },
        )

    # Assign admin role to kc-admin
    users = _keycloak_api_get(f"{KC_REALM}/users?username={KC_ADMIN_USER}", token)
    if users:
        kc_admin_id = users[0]["id"]
        admin_role = _keycloak_api_get(f"{KC_REALM}/roles/admin", token)
        _keycloak_api(
            "POST",
            f"{KC_REALM}/users/{kc_admin_id}/role-mappings/realm",
            token,
            [admin_role],
        )


@pytest.fixture
def browser_context(browser):
    """Standard browser context for auth E2E tests."""
    context = browser.new_context(
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    yield context
    context.close()


def _open_settings_auth_tab(page, tab_name: str = "LDAP/AD"):
    """Navigate to Settings > Authentication > specified tab.

    Helper to open the settings modal and navigate to an authentication sub-tab.
    Uses robust selectors and waits to handle modal animations and backdrops.
    """
    # Open user dropdown
    page.click(".user-button")
    page.wait_for_selector(".dropdown-item", state="visible", timeout=5000)

    # Click Settings
    page.click(".dropdown-item:has-text('Settings')")

    # Wait for the settings modal to fully render
    page.wait_for_selector(".settings-sidebar", state="visible", timeout=10000)
    # The nav item's own `wait_for(state="visible")` below already polls, so a fixed
    # wait here is pure waste (issue #431).

    # Click Authentication nav item in the sidebar
    auth_nav = page.locator(".settings-sidebar button.nav-item:has-text('Authentication')")
    auth_nav.scroll_into_view_if_needed()
    auth_nav.wait_for(state="visible", timeout=5000)
    auth_nav.click()

    # Wait for loading to finish (the auth-settings panel loads configs from API)
    page.wait_for_selector(".auth-settings", state="visible", timeout=15000)

    # Wait for the "Loading configuration..." message to disappear
    loading_indicator = page.locator(".auth-settings .loading")
    try:
        loading_indicator.wait_for(state="hidden", timeout=10000)
    except Exception:
        pass  # Loading might already be done

    # Wait for the authentication tabs to appear
    page.wait_for_selector(".auth-settings .tabs", state="visible", timeout=10000)

    # Click the specific sub-tab using JavaScript to ensure the Svelte click handler fires
    # The force=True approach can set CSS classes without triggering reactivity
    tab_index = {
        "Local Auth": 0,
        "LDAP/AD": 1,
        "OIDC": 2,
        "PKI/Certificate": 3,
        "Sessions": 4,
    }
    idx = tab_index.get(tab_name, 1)
    page.evaluate(f"document.querySelectorAll('.auth-settings .tabs button.tab')[{idx}].click()")
    # Kept (issue #431): the tab swap is a local Svelte re-render with no network activity,
    # and every caller's first move is a non-auto-waiting `is_checked()` on a checkbox that
    # only exists once the new tab's panel has rendered.
    page.wait_for_timeout(1000)


def _click_and_expect_ok(page, button_selector: str, method: str, path: str) -> None:
    """Click, then assert the API call it makes really succeeded.

    ``wait_for_load_state("networkidle")`` returns at once on a page that already loaded,
    so the old "no error toast" check ran before the request answered and could not fail:
    LDAP was later reported disabled with no sign of why. This waits for the reply.
    """
    with page.expect_response(
        lambda r: r.request.method == method and r.url.split("?", 1)[0].endswith(path)
    ) as info:
        page.locator(button_selector).click()
    response = info.value
    assert response.ok, f"{method} {path} answered {response.status}: {response.text()[:300]}"


@pytest.fixture
def admin_page(browser_context, base_url: str):
    """Log in as the local super_admin and return the page."""
    page = browser_context.new_page()
    page.goto(f"{base_url}/login")
    page.wait_for_load_state("networkidle")

    page.fill("#email", APP_ADMIN_EMAIL)
    page.fill("#password", APP_ADMIN_PASSWORD)
    page.click("button[type=submit]")
    # Auto-wait for the redirect off /login instead of a fixed 3 s (issue #431).
    expect(page).not_to_have_url(re.compile(r"/login"), timeout=15000)

    # Should be on gallery/dashboard now
    assert "/login" not in page.url, f"Admin login failed, still at {page.url}"
    yield page
    page.close()


# ---------------------------------------------------------------------------
# LDAP Configuration Tests
# ---------------------------------------------------------------------------


@pytest.mark.auth
@pytest.mark.ldap
class TestLDAPConfiguration:
    """Configure LDAP via the admin UI and verify it works."""

    def test_configure_ldap_settings(self, admin_page):
        """Open settings, go to Authentication > LDAP/AD, fill in LLDAP config, and save."""
        page = admin_page

        _open_settings_auth_tab(page, "LDAP/AD")

        # Enable LDAP
        enable_label = page.locator("label:has-text('Enable LDAP/Active Directory')")
        enable_checkbox = enable_label.locator("input[type=checkbox]")
        if not enable_checkbox.is_checked():
            enable_checkbox.check()
            # Kept (issue #431): enabling LDAP reveals the config fields via a local Svelte
            # re-render — no network activity to settle on, and the `is_checked()` calls
            # further down cannot auto-wait.
            page.wait_for_timeout(500)

        # Fill in LLDAP connection details. The backend runs inside Docker, so it uses the
        # overlay's network alias, over LDAPS with certificate verification ON (the CA is the
        # one docker-compose.ldap-test-trust.yml mounts). Plaintext is refused by the backend.
        page.fill("#ldap_server", LLDAP_BACKEND_HOST)
        page.fill("#ldap_port", str(LLDAPS_BACKEND_PORT))

        # StartTLS first: it is disabled (not cleared) once LDAPS is on.
        tls_label = page.locator("label:has-text('Use StartTLS')")
        tls_checkbox = tls_label.locator("input[type=checkbox]")
        if tls_checkbox.is_checked():
            tls_checkbox.uncheck()

        ssl_label = page.locator("label:has-text('Use SSL (LDAPS)')")
        ssl_checkbox = ssl_label.locator("input[type=checkbox]")
        if not ssl_checkbox.is_checked():
            ssl_checkbox.check()

        page.fill("#ldap_ca_cert_file", LLDAP_BACKEND_CA_FILE)
        # The certificate lists the alias, so no name override is needed.
        page.fill("#ldap_tls_server_name", "")
        # Verification stays ON: this suite proves the verified path, never the skip flag.
        skip_verify = page.locator("label:has-text('Do not verify')").locator(
            "input[type=checkbox]"
        )
        expect(skip_verify).to_have_count(1)
        if skip_verify.is_checked():
            skip_verify.uncheck()
        expect(skip_verify).not_to_be_checked()

        # Bind credentials
        page.fill("#ldap_bind_dn", LLDAP_BIND_DN)
        page.fill("#ldap_bind_password", LLDAP_ADMIN_PASSWORD)
        page.fill("#ldap_search_base", LLDAP_BASE_DN)

        # User attributes - LLDAP uses 'uid' not 'sAMAccountName'
        page.fill("#ldap_username_attr", "uid")
        page.fill("#ldap_email_attr", "mail")
        page.fill("#ldap_name_attr", "cn")

        # User search filter - LLDAP uses uid, not sAMAccountName
        page.fill("#ldap_user_search_filter", "(uid={username})")

        # Group settings - LLDAP doesn't support memberOf attribute
        # Clear group_attr since LLDAP doesn't expose memberOf on user entries
        page.fill("#ldap_group_attr", "")

        # Disable recursive groups (LLDAP doesn't support it)
        recursive_label = page.locator("label:has-text('Resolve nested groups')")
        recursive_checkbox = recursive_label.locator("input[type=checkbox]")
        if recursive_checkbox.is_checked():
            recursive_checkbox.uncheck()

        page.fill("#ldap_admin_groups", "")
        page.fill("#ldap_admin_users", LDAP_ADMIN_USER)

        # Save
        _click_and_expect_ok(
            page,
            ".auth-settings button:has-text('Save Configuration')",
            "PUT",
            "/admin/auth-config/ldap",
        )
        error_visible = page.locator(".toast-error, .error").count() > 0
        assert not error_visible, "Error appeared after saving LDAP config"

    def test_ldap_test_connection(self, admin_page):
        """Click 'Test Connection' and verify it succeeds."""
        page = admin_page
        _open_settings_auth_tab(page, "LDAP/AD")

        _click_and_expect_ok(
            page,
            ".auth-settings button:has-text('Test Connection')",
            "POST",
            "/admin/auth-config/ldap/test",
        )

        # The panel reports the result as a toast carrying the backend's message, so a refused
        # TLS handshake (wrong CA, name mismatch, plaintext) shows the failure text instead.
        # Waiting for the success text is the assertion: it times out when the test fails.
        success_toast = page.get_by_text("LDAP connection successful")
        expect(success_toast.first).to_be_visible(timeout=15000)
        expect(page.get_by_text("LDAP connection failed")).to_have_count(0)


@pytest.mark.auth
@pytest.mark.ldap
class TestLDAPLogin:
    """Test LDAP user login through the frontend."""

    def test_ldap_admin_login(self, browser_context, base_url: str):
        """LDAP admin user should be able to log in via the login form."""
        page = browser_context.new_page()
        page.goto(f"{base_url}/login")
        page.wait_for_load_state("networkidle")

        page.fill("#email", LDAP_ADMIN_USER)
        page.fill("#password", LDAP_ADMIN_PASSWORD)
        page.click("button[type=submit]")
        # Auto-wait for the redirect off /login instead of a fixed 5 s (issue #431).
        expect(page).not_to_have_url(re.compile(r"/login"), timeout=15000)

        assert "/login" not in page.url, f"LDAP admin login failed, still at {page.url}"
        page.close()

    def test_ldap_regular_user_login(self, browser_context, base_url: str):
        """LDAP regular user should be able to log in."""
        page = browser_context.new_page()
        page.goto(f"{base_url}/login")
        page.wait_for_load_state("networkidle")

        page.fill("#email", LDAP_REGULAR_USER)
        page.fill("#password", LDAP_REGULAR_PASSWORD)
        page.click("button[type=submit]")
        # Auto-wait for the redirect off /login instead of a fixed 5 s (issue #431).
        expect(page).not_to_have_url(re.compile(r"/login"), timeout=15000)

        assert "/login" not in page.url, f"LDAP user login failed, still at {page.url}"
        page.close()

    def test_ldap_wrong_password_rejected(self, browser_context, base_url: str):
        """Wrong password should be rejected for LDAP users.

        Uses ``LDAP_NEGATIVE_USER``, not ``LDAP_ADMIN_USER``. The account is real in LLDAP
        — which is the point, since a bad bind for an existing user is a different code
        path from an unknown user — but it is never logged in successfully anywhere in this
        suite, so the app never provisions a local ``User`` row for it and its lockout
        bucket belongs to no account. Aimed at ``ldap-admin``, these failures landed in the
        bucket of the account ``test_ldap_admin_login`` needs (``canonical_identifier``
        collapses an ``ldap_uid`` onto the resolved account's email), and lockout is
        progressive — see the rule in ``backend/tests/CLAUDE.md``.
        """
        page = browser_context.new_page()
        page.goto(f"{base_url}/login")
        page.wait_for_load_state("networkidle")

        page.fill("#email", LDAP_NEGATIVE_USER)
        page.fill("#password", "wrongpassword")
        page.click("button[type=submit]")
        # Settle on the rejected login request; the assertion is that we did NOT
        # navigate, which no locator can auto-wait for (issue #431).
        page.wait_for_load_state("networkidle")

        # BOTH halves, not an `or` chain over them. `"/login" in page.url or #password
        # is visible` is true on a page that never navigated AND on one that crashed to
        # a blank document, so the only assertion in this test could not fail for the
        # reason it is named for. The third line is the real negative: the gallery
        # toolbar a SUCCESSFUL login renders must not be there.
        # (Same repair as `test_login.py::test_wrong_password`, against the same page.)
        expect(page).to_have_url(re.compile(r"/login"))
        expect(page.locator("#password")).to_be_visible()
        expect(page.locator(".gallery-action-buttons")).to_have_count(0)
        page.close()

    def test_ldap_login_with_email(self, browser_context, base_url: str):
        """LDAP user should also be able to log in using their email."""
        page = browser_context.new_page()
        page.goto(f"{base_url}/login")
        page.wait_for_load_state("networkidle")

        page.fill("#email", LDAP_ADMIN_EMAIL)
        page.fill("#password", LDAP_ADMIN_PASSWORD)
        page.click("button[type=submit]")
        # Auto-wait for the redirect off /login instead of a fixed 5 s (issue #431).
        expect(page).not_to_have_url(re.compile(r"/login"), timeout=15000)

        assert "/login" not in page.url, f"LDAP email login failed, still at {page.url}"
        page.close()


# ---------------------------------------------------------------------------
# Keycloak Configuration Tests
# ---------------------------------------------------------------------------


@pytest.mark.auth
@pytest.mark.keycloak
class TestOIDCConfiguration:
    """Configure Keycloak via the admin UI."""

    def test_configure_oidc_settings(self, admin_page, base_url: str):
        """Open settings, go to Authentication > OIDC/Keycloak, fill in config, and save."""
        page = admin_page
        _open_settings_auth_tab(page, "OIDC")

        # Enable Keycloak
        enable_label = page.locator("label:has-text('Enable OIDC Authentication')")
        enable_checkbox = enable_label.locator("input[type=checkbox]")
        if not enable_checkbox.is_checked():
            enable_checkbox.check()
            # Kept (issue #431): enabling OIDC reveals the config fields via a local Svelte
            # re-render — no network activity to settle on, and the `is_checked()` calls
            # further down cannot auto-wait.
            page.wait_for_timeout(500)

        # Server config - public URL (browser accesses this)
        page.fill("#oidc_server_url", KEYCLOAK_URL)
        # Internal URL (backend container to Keycloak container)
        page.fill("#oidc_internal_url", KEYCLOAK_INTERNAL_URL)
        page.fill("#oidc_realm", KC_REALM)

        # Client config
        page.fill("#oidc_client_id", KC_CLIENT_ID)
        page.fill("#oidc_client_secret", KC_CLIENT_SECRET)

        # Callback URL — the SPA's `/login` route, NOT `<backend>/api/auth/oidc/callback`.
        #
        # This value is both the `redirect_uri` the IdP sends the BROWSER to and the
        # `redirect_uri` replayed at token exchange (`auth/oidc/flow.py`), so it has to be a
        # page the SPA serves. `/login` reads `?code=&state=` on mount and XHRs them to
        # `GET /api/auth/oidc/callback`, which answers with JSON + `Set-Cookie`.
        #
        # It used to be `{backend_url}/api/auth/oidc/callback`, which navigates the browser
        # straight at that JSON endpoint: cookies are set, but the response is a JSON document
        # on the BACKEND origin and the user never returns to the app. The tests below could
        # not see it — they wrapped the whole flow in `except Exception: pass` — so the wrong
        # value survived. `docs/OIDC_SETUP.md`, `docs/AUTH_DEPLOYMENT_GUIDE.md`,
        # `docs-site/docs/authentication/oidc.md`, `.env.example` and `oidc.py`'s own module
        # docstring all say "frontend login page, NOT backend API"; this now agrees with them.
        page.fill("#oidc_callback_url", f"{base_url}/login")

        # Role mapping
        page.fill("#oidc_admin_role", "admin")

        # Security - ensure PKCE is enabled, audience verification off
        pkce_label = page.locator("label:has-text('Use PKCE')")
        pkce_checkbox = pkce_label.locator("input[type=checkbox]")
        if not pkce_checkbox.is_checked():
            pkce_checkbox.check()

        audience_label = page.locator("label:has-text('Verify Token Audience')")
        audience_checkbox = audience_label.locator("input[type=checkbox]")
        if audience_checkbox.is_checked():
            audience_checkbox.uncheck()

        # Save
        _click_and_expect_ok(
            page,
            ".auth-settings button:has-text('Save Configuration')",
            "PUT",
            "/admin/auth-config/oidc",
        )
        error_visible = page.locator(".toast-error, .error").count() > 0
        assert not error_visible, "Error appeared after saving Keycloak config"


@pytest.mark.auth
@pytest.mark.keycloak
class TestOIDCLogin:
    """Test Keycloak OIDC login flow through the frontend."""

    def test_oidc_redirect_flow(self, browser_context, base_url: str, backend_url: str):
        """Clicking the SSO button should redirect to the provider's login page."""
        page = browser_context.new_page()
        try:
            page.goto(f"{base_url}/login")
            page.wait_for_load_state("networkidle")

            _start_oidc_login(page, backend_url)

            assert "/realms/" in page.url, f"Expected redirect to Keycloak, got {page.url}"
        finally:
            page.close()

    def test_oidc_admin_login_full_flow(self, browser_context, base_url: str, backend_url: str):
        """Complete the full Keycloak OIDC login flow with the admin user."""
        page = browser_context.new_page()
        try:
            page.goto(f"{base_url}/login")
            page.wait_for_load_state("networkidle")

            _start_oidc_login(page, backend_url)

            # Fill in Keycloak login form
            page.fill("#username", KC_ADMIN_USER)
            page.fill("#password", KC_ADMIN_PASSWORD)
            page.click("#kc-login")

            # Back on the app after the callback. This wait is load-bearing and must NOT be
            # folded into the `/login` check below: Keycloak's own rejection page lives at
            # `/realms/<realm>/login-actions/authenticate`, which contains the substring
            # `/login`, so `not_to_have_url(r"/login")` alone would pass while the browser
            # was still sitting on the IdP.
            expect(page).to_have_url(
                re.compile(rf"^{re.escape(base_url)}(/|$)"), timeout=OIDC_CALLBACK_MS
            )
            expect(page).not_to_have_url(re.compile(r"/login"), timeout=OIDC_CALLBACK_MS)
            assert "/login" not in page.url, f"Keycloak login did not complete, still at {page.url}"
        finally:
            page.close()

    def test_keycloak_regular_user_login(self, browser_context, base_url: str, backend_url: str):
        """Regular Keycloak user can log in via OIDC flow."""
        page = browser_context.new_page()
        try:
            page.goto(f"{base_url}/login")
            page.wait_for_load_state("networkidle")

            _start_oidc_login(page, backend_url)

            page.fill("#username", KC_REGULAR_USER)
            page.fill("#password", KC_REGULAR_PASSWORD)
            page.click("#kc-login")

            # See test_oidc_admin_login_full_flow for why both URL assertions are needed.
            expect(page).to_have_url(
                re.compile(rf"^{re.escape(base_url)}(/|$)"), timeout=OIDC_CALLBACK_MS
            )
            expect(page).not_to_have_url(re.compile(r"/login"), timeout=OIDC_CALLBACK_MS)
            assert "/login" not in page.url, (
                f"Keycloak regular user login failed, still at {page.url}"
            )
        finally:
            page.close()

    def test_keycloak_wrong_credentials_rejected(
        self, browser_context, base_url: str, backend_url: str
    ):
        """Wrong Keycloak credentials should show error on Keycloak login page."""
        page = browser_context.new_page()
        try:
            page.goto(f"{base_url}/login")
            page.wait_for_load_state("networkidle")

            _start_oidc_login(page, backend_url)

            page.fill("#username", KC_ADMIN_USER)
            page.fill("#password", "wrongpassword")
            page.click("#kc-login")
            # Settle on Keycloak's rejected form POST; the assertion is that we did NOT
            # leave the IdP login page, which no locator can auto-wait for (issue #431).
            page.wait_for_load_state("networkidle")

            # Should still be on the Keycloak login page with an error
            assert "/realms/" in page.url, (
                f"Wrong credentials should keep user on Keycloak login page, got {page.url}"
            )
        finally:
            page.close()


# ---------------------------------------------------------------------------
# Combined auth method tests
# ---------------------------------------------------------------------------


@pytest.mark.auth
@pytest.mark.ldap
@pytest.mark.keycloak
class TestHybridAuthentication:
    """Test that multiple auth methods work simultaneously."""

    def test_local_login_still_works(self, browser_context, base_url: str):
        """Local admin login should still work alongside LDAP and Keycloak."""
        page = browser_context.new_page()
        page.goto(f"{base_url}/login")
        page.wait_for_load_state("networkidle")

        page.fill("#email", APP_ADMIN_EMAIL)
        page.fill("#password", APP_ADMIN_PASSWORD)
        page.click("button[type=submit]")
        # Auto-wait for the redirect off /login instead of a fixed 3 s (issue #431).
        expect(page).not_to_have_url(re.compile(r"/login"), timeout=15000)

        assert "/login" not in page.url, "Local admin login should still work in hybrid mode"
        page.close()

    def test_auth_methods_endpoint_shows_all(self, browser_context, backend_url: str):
        """The /auth/methods endpoint should report LDAP and Keycloak as enabled."""
        page = browser_context.new_page()
        resp = page.request.get(f"{backend_url}/api/auth/methods")
        data = resp.json()

        assert data.get("ldap_enabled") is True, "LDAP should be reported as enabled"
        assert data.get("keycloak_enabled") is True, "Keycloak should be reported as enabled"
        assert "local" in data.get("methods", []), "Local auth should still be available"
        page.close()

    def test_login_page_shows_keycloak_button(self, browser_context, base_url: str):
        """Login page should display the Keycloak/SSO login button when Keycloak is enabled.

        ``expect(...).to_be_visible``, not ``count() > 0`` — the same auto-waiting
        assertion ``_start_oidc_login`` already uses on this exact locator.
        ``count()`` does not wait, and the login card is gated behind
        ``authMethodsLoaded`` (``login/+page.svelte``): until ``GET
        /api/auth/methods`` answers, the page renders a spinner and the SSO button
        does not exist yet. ``networkidle`` does not close that window — this test
        was observed failing in 2 of 4 consecutive class runs and passing every
        time it ran alone, with the button provably present in a real browser
        (``document.querySelectorAll('button.oidc-button').length === 1``) and
        26/26 ``200``s on ``/api/auth/methods`` in the run that passed.

        Found while fixing the two OIDC login tests below, which used to burn
        60 s of timeout doing nothing; with them completing, the class runs in
        ~36 s instead of ~145 s and this race started landing.
        """
        page = browser_context.new_page()
        page.goto(f"{base_url}/login")
        page.wait_for_load_state("networkidle")

        expect(page.locator("button.oidc-button")).to_be_visible(timeout=OIDC_REDIRECT_MS)
        page.close()
