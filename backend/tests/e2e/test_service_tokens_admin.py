"""E2E: the service token admin flow (#1393), driven through the Settings UI.

A super_admin creates a service account and a read+submit token in Settings > Authentication >
Service tokens, sees the secret once, calls the API with it (scoped: a file lookup answers 404,
not 401; a human-only route answers 403), revokes it in the UI, and the next call is 401.
Teardown deletes the service account through the API so no dev data persists.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest
import requests
from playwright.sync_api import Page
from playwright.sync_api import expect
from privacy_ui import open_settings_section
from timeouts import APP_SHELL_READY_MS

pytestmark = pytest.mark.settings

_TOKEN_RE = re.compile(r"otst_[0-9a-f]{32}_[A-Za-z0-9_-]{43}")


@pytest.fixture
def account_name(api_session: requests.Session, backend_url: str) -> Any:
    name = f"e2e-svc-{uuid.uuid4().hex[:8]}"
    yield name
    page = api_session.get(f"{backend_url}/api/admin/service-accounts", params={"limit": 200})
    for item in page.json().get("items", []):
        if item["name"] == name:
            api_session.delete(f"{backend_url}/api/admin/users/{item['uuid']}")


@pytest.fixture
def admin_home(browser: Any, shared_auth_state: str, base_url: str) -> Any:
    context = browser.new_context(
        storage_state=shared_auth_state,
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    page = context.new_page()
    page.goto(base_url)
    page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)
    yield page
    page.close()
    context.close()


def _bearer(backend_url: str, path: str, token: str) -> int:
    # A bare session: no cookies, no CSRF header, so only the bearer token authenticates.
    return requests.get(
        f"{backend_url}{path}", headers={"Authorization": f"Bearer {token}"}, timeout=30
    ).status_code


def test_service_token_lifecycle(admin_home: Page, backend_url: str, account_name: str) -> None:
    page = admin_home
    open_settings_section(page, "Authentication")
    page.get_by_role("tab", name="Service tokens").click()

    page.get_by_label("Account name").fill(account_name)
    page.get_by_role("button", name="Create account").click()
    row = page.get_by_test_id("service-account").filter(has_text=account_name)
    expect(row).to_be_visible(timeout=15000)

    row.get_by_role("button", name="Add token").click()
    page.get_by_label("Token name").fill("e2e-token")
    page.get_by_label(re.compile("Submit media")).check()
    page.get_by_label(re.compile("Read media")).check()
    page.get_by_role("button", name="Create", exact=True).click()

    secret_box = page.get_by_test_id("service-token-secret")
    expect(secret_box).to_be_visible(timeout=15000)
    # The <code> alone: the box also holds the Copy button, whose label is not the token.
    token = secret_box.locator("code").inner_text().strip()
    assert _TOKEN_RE.fullmatch(token), "the modal must show a well-formed otst_ token"
    expect(secret_box.get_by_role("button")).to_be_visible()

    # Scoped to the secret's own dialog, and exact: its header X is named "Close dialog", and the
    # page holds other buttons with "Close" in their name (strict mode refuses an ambiguous match).
    secret_dialog = page.get_by_role("dialog").filter(has=secret_box)
    secret_dialog.get_by_role("button", name="Close", exact=True).click()
    expect(secret_box).to_have_count(0)
    assert token not in page.content(), "the secret must not remain in the page after closing"

    assert _bearer(backend_url, f"/api/files/{uuid.uuid4()}", token) == 404
    assert _bearer(backend_url, "/api/users/me", token) == 403

    token_row = page.get_by_test_id("service-token-row").filter(has_text="e2e-token")
    token_row.get_by_role("button", name="Revoke").click()
    # The settings modal is a dialog too and holds the row's own Revoke button.
    page.get_by_test_id("confirm-dialog-confirm").click()
    expect(token_row.get_by_text("Revoked")).to_be_visible(timeout=15000)

    assert _bearer(backend_url, f"/api/files/{uuid.uuid4()}", token) == 401
