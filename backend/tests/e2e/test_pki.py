"""
PKI Certificate E2E Tests with Playwright

Tests verify PKI/X.509 certificate-based authentication through the browser:
- Admin certificate login flow
- Regular user certificate login flow
- No-certificate fallback to login page
- Role-based UI differences
- Certificate info display in settings

Requirements:
- PKI overlay running (or PKI container started by run-auth-e2e.sh)
- Frontend at https://localhost:5182 (PKI HTTPS port)
- Test certs at scripts/ops/pki/test-certs/clients/
- Set RUN_PKI_E2E=true to enable these tests

Run:
    RUN_PKI_E2E=true pytest backend/tests/e2e/test_pki.py -v --headed
"""

import base64
import os
from pathlib import Path

import pytest
from playwright.sync_api import Page

from tests.fixtures.env_gate import gate_enabled
from tests.fixtures.stack_preflight import observed_ports

# Skip entire module unless PKI E2E is explicitly enabled
pytestmark = pytest.mark.skipif(
    not gate_enabled("RUN_PKI_E2E"),
    reason="PKI E2E tests require RUN_PKI_E2E=true and PKI overlay running",
)

# PKI HTTPS URL: PKI_E2E_URL, else the PKI_HTTPS_PORT the resolved stack publishes. No literal
# default: stock 5182 is the live stack's PKI listener, not a safe guess for another project.
_pki_port = observed_ports().get("PKI_HTTPS_PORT") if gate_enabled("RUN_PKI_E2E") else None
PKI_URL = os.environ.get("PKI_E2E_URL") or (f"https://localhost:{_pki_port}" if _pki_port else "")

# Test certificate paths
_project_root = Path(__file__).resolve().parents[3]
CERTS_DIR = _project_root / "scripts" / "ops" / "pki" / "test-certs"
CA_CERT = CERTS_DIR / "ca" / "ca.crt"
# Deliberately NOT clients/admin.p12 (issue #593): that cert's email is
# admin@example.com, which collides with the shared dev super_admin account.
# auth/account_linking.assert_email_link_permitted() refuses ANY email-matched
# link onto a super_admin unconditionally, so an admin.p12 login always 401'd
# once that guard shipped. pkiadmin.p12 (CN "PKI Admin User", email
# pkiadmin@example.com) has no pre-existing DB row, so PKI JIT-provisions a new
# account at the 'admin' role (external IdPs never grant super_admin) instead.
ADMIN_PFX = CERTS_DIR / "clients" / "pkiadmin.p12"
TESTUSER_PFX = CERTS_DIR / "clients" / "testuser.p12"
PFX_PASSPHRASE = "changeit"

# Sidebar nav item that owns the security/certificate panel
# (settings.profile.title, English UI).
PROFILE_NAV_LABEL = "Profile & Security"


def _make_client_cert_config(pfx_path: Path, origin: str):
    """Build Playwright client_certificates config for a .p12 file."""
    return [
        {
            "origin": origin,
            "pfxPath": str(pfx_path),
            "passphrase": PFX_PASSPHRASE,
        }
    ]


def _pki_login(page: Page, pki_origin: str):
    """Navigate to PKI frontend, click certificate button, wait for gallery redirect."""
    page.goto(pki_origin)
    page.wait_for_load_state("networkidle")

    pki_button = page.locator("button:has-text('Certificate'), a:has-text('Certificate')")
    if pki_button.count() > 0:
        pki_button.first.click()

    # Wait for navigation away from login page
    page.wait_for_function(
        "() => !window.location.pathname.includes('/login')",
        timeout=15000,
    )
    page.wait_for_load_state("networkidle")


def _open_settings(page: Page):
    """Open settings modal via the user dropdown menu."""
    page.click(".user-button")
    page.wait_for_selector(".dropdown-item", state="visible", timeout=5000)
    page.click(".dropdown-item:has-text('Settings')")
    page.wait_for_selector(".settings-sidebar", state="visible", timeout=10000)


def _open_security_settings(page: Page):
    """Open Settings -> Profile & Security (where CertificateInfo renders).

    There is no "Security" nav item: SecuritySettings.svelte — which renders
    CertificateInfo for PKI users — is a child of UserProfileSettings.svelte,
    reachable only through the Profile nav item.
    """
    _open_settings(page)
    profile_nav = page.locator(".settings-sidebar .nav-item", has_text=PROFILE_NAV_LABEL).first
    profile_nav.wait_for(state="visible", timeout=5000)
    profile_nav.click()
    page.wait_for_selector(".security-settings", state="visible", timeout=10000)


@pytest.fixture
def pki_origin():
    """Return the PKI origin (scheme + host + port) for cert matching."""
    return PKI_URL


@pytest.fixture
def admin_cert_context(browser, pki_origin):
    """Browser context with admin client certificate."""
    context = browser.new_context(
        ignore_https_errors=True,
        client_certificates=_make_client_cert_config(ADMIN_PFX, pki_origin),
        viewport={"width": 1920, "height": 1080},
    )
    yield context
    context.close()


@pytest.fixture
def testuser_cert_context(browser, pki_origin):
    """Browser context with testuser client certificate."""
    context = browser.new_context(
        ignore_https_errors=True,
        client_certificates=_make_client_cert_config(TESTUSER_PFX, pki_origin),
        viewport={"width": 1920, "height": 1080},
    )
    yield context
    context.close()


@pytest.fixture
def no_cert_context(browser):
    """Browser context without any client certificate."""
    context = browser.new_context(
        ignore_https_errors=True,
        viewport={"width": 1920, "height": 1080},
    )
    yield context
    context.close()


@pytest.mark.pki
class TestPKILoginFlow:
    """Test PKI certificate login flows."""

    def test_admin_cert_login(self, admin_cert_context, pki_origin):
        """Admin certificate should authenticate and redirect to gallery."""
        page = admin_cert_context.new_page()
        _pki_login(page, pki_origin)
        assert "/login" not in page.url, f"Expected redirect from login, still at {page.url}"
        page.close()

    def test_testuser_cert_login(self, testuser_cert_context, pki_origin):
        """Regular user certificate should authenticate and redirect to gallery."""
        page = testuser_cert_context.new_page()
        _pki_login(page, pki_origin)
        assert "/login" not in page.url, f"Expected redirect from login, still at {page.url}"
        page.close()

    def test_no_cert_shows_login_page(self, no_cert_context, pki_origin):
        """Without a certificate, user should see the login page."""
        page = no_cert_context.new_page()
        page.goto(pki_origin)
        page.wait_for_load_state("networkidle")

        assert "/login" in page.url, f"Expected redirect to the login page, URL is {page.url}"
        assert page.locator("#email").is_visible(), "login form must render without a certificate"
        page.close()


@pytest.mark.pki
class TestPKIUserRoles:
    """Test that certificate roles map to correct UI permissions."""

    def test_admin_cert_sees_admin_ui(self, admin_cert_context, pki_origin):
        """Admin certificate user should see admin-specific UI elements."""
        page = admin_cert_context.new_page()
        _pki_login(page, pki_origin)
        _open_settings(page)

        # Admin users should see admin-only nav items (User Management, Authentication)
        # Note: System Statistics is visible to all users
        admin_nav = page.locator(".settings-sidebar button.nav-item:has-text('User Management')")
        assert admin_nav.count() > 0, "Admin user should see User Management in settings"
        page.close()

    def test_regular_cert_no_admin_ui(self, testuser_cert_context, pki_origin):
        """Regular certificate user should NOT see admin UI elements."""
        page = testuser_cert_context.new_page()
        _pki_login(page, pki_origin)
        _open_settings(page)

        # Regular users should NOT see admin-only sections
        admin_nav = page.locator(".settings-sidebar button.nav-item:has-text('User Management')")
        assert admin_nav.count() == 0, "Regular user should not see User Management"
        page.close()


@pytest.mark.pki
class TestPKICertificateDisplay:
    """Test that certificate information is displayed in the settings panel."""

    def test_cert_info_visible_in_settings(self, admin_cert_context, pki_origin):
        """After PKI login, certificate/PKI info should be visible in settings."""
        page = admin_cert_context.new_page()
        _pki_login(page, pki_origin)
        _open_security_settings(page)

        info = page.locator(".certificate-info")
        info.wait_for(state="visible", timeout=10000)
        assert info.locator(".cert-item", has_text="Fingerprint").count() == 1
        assert info.locator(".cert-item", has_text="Serial Number").count() == 1
        page.close()

    def test_cert_shows_subject_dn(self, admin_cert_context, pki_origin):
        """Certificate Subject DN should be displayed in settings."""
        page = admin_cert_context.new_page()
        _pki_login(page, pki_origin)
        _open_security_settings(page)

        # pkiadmin.p12's subject is CN=PKI Admin User (scripts/ops/pki/setup-test-pki.sh); the
        # rendered DN must be the one that was presented, not any text containing "admin".
        info = page.locator(".certificate-info")
        info.wait_for(state="visible", timeout=10000)
        subject_dn = info.locator(".cert-item", has_text="Subject DN").locator("pre").inner_text()
        assert "CN=PKI Admin User" in subject_dn, f"unexpected subject DN: {subject_dn!r}"
        page.close()


@pytest.mark.pki
class TestPKILiveSocketRoute:
    """The live socket's route on the PKI listener (`/engine/<engine>/v1/live`).

    Browsers reach the engine through the same nginx that terminates mTLS, so the route must
    exist there as well as in the plain nginx overlay. A handshake without a token is refused
    by the engine itself (400, never an nginx 404/502), which tells "the engine answered"
    from "the proxy has no such route" or "the engine is not running".
    """

    _UPGRADE = {
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
    }

    def test_listed_engine_answers_through_the_pki_listener(self, admin_cert_context, pki_origin):
        response = admin_cert_context.request.get(
            f"{pki_origin}/engine/ot-engine/v1/live", headers=self._UPGRADE
        )
        assert response.status == 400, (
            f"expected the engine to refuse a token-less handshake, got {response.status}: "
            f"{response.text()[:200]!r} (404 = no route on the PKI nginx, 502 = engine down)"
        )

    def test_unlisted_engine_name_is_not_proxied(self, admin_cert_context, pki_origin):
        response = admin_cert_context.request.get(
            f"{pki_origin}/engine/not-an-engine/v1/live", headers=self._UPGRADE
        )
        assert response.status == 404, (
            f"allow-list must refuse unknown hosts, got {response.status}"
        )
