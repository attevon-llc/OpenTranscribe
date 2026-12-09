"""E2E: the "Privacy & data rights" settings section (issue #1132, lane L5).

Two journeys, both leaving the stack as they found it:

* an administrator previews a preset, sees the server's diff, applies it, and the settings are put
  back to the snapshot taken before (every key the preset writes, including the two it writes
  through their owning screens: the content-access log and self-service erasure);
* a plain user (the throwaway ``second_user``, deleted at the end of the session) requests an export
  of their own data and sees it in the list.

The section is Settings > System > "Privacy & data rights"; the admin tabs are ``Policy``,
``Consent``, ``Retention`` and ``Requests``, and everyone has ``My data``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
import requests
from playwright.sync_api import Page
from playwright.sync_api import expect
from privacy_ui import open_settings_section

pytestmark = pytest.mark.settings

SECTION = "Privacy & data rights"
PRESET = "us_biometric"


def _admin(admin_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_token}"}


@pytest.fixture
def privacy_policy_restored(backend_url: str, admin_token: str) -> Iterator[dict[str, Any]]:
    """Snapshot the whole privacy policy; put every value back afterwards, whatever happened."""
    headers = _admin(admin_token)
    before = requests.get(f"{backend_url}/api/admin/privacy-policy", headers=headers, timeout=30)
    assert before.status_code == 200, before.text
    snapshot = before.json()
    try:
        yield snapshot
    finally:
        requests.put(
            f"{backend_url}/api/admin/privacy-policy",
            headers=headers,
            json={"settings": snapshot["settings"]},
            timeout=30,
        )
        # A preset also writes two values that other screens own; restore them through their routes.
        requests.put(
            f"{backend_url}/api/admin/audit/content-access",
            headers=headers,
            json={"enabled": snapshot["linked"]["access_log_enabled"]["value"]},
            timeout=30,
        )
        requests.put(
            f"{backend_url}/api/admin/self-erasure",
            headers=headers,
            json={"enabled": snapshot["linked"]["self_erasure_enabled"]["value"]},
            timeout=30,
        )


class TestPresetRoundTrip:
    def test_preview_shows_the_diff_and_apply_writes_it(
        self,
        authenticated_page: Page,
        backend_url: str,
        admin_token: str,
        privacy_policy_restored: dict[str, Any],
    ) -> None:
        page = authenticated_page
        open_settings_section(page, SECTION, exact=True)
        page.locator("#tab-pd-policy").click()

        page.locator(f'[data-testid="preset-preview-{PRESET}"]').click()
        expect(page.locator('[data-testid="preset-diff"]')).to_be_visible(timeout=15000)
        # Nothing is written by looking.
        current = requests.get(
            f"{backend_url}/api/admin/privacy-policy", headers=_admin(admin_token), timeout=30
        ).json()
        assert current["settings"] == privacy_policy_restored["settings"]

        with page.expect_response(
            lambda r: r.request.method == "POST" and f"/presets/{PRESET}/apply" in r.url
        ) as applied:
            page.locator('[data-testid="preset-apply"]').click()
        assert applied.value.status == 200

        after = requests.get(
            f"{backend_url}/api/admin/privacy-policy", headers=_admin(admin_token), timeout=30
        ).json()
        assert after["preset"]["name"] == PRESET
        # The card says which preset is in force.
        expect(page.locator(f'[data-testid="preset-{PRESET}"]')).to_contain_text("Applied")


class TestMyExport:
    def test_requesting_an_export_lists_it(self, second_user_page: Page) -> None:
        page = second_user_page
        open_settings_section(page, SECTION, exact=True)
        request_button = page.locator('[data-testid="export-request"]')
        expect(request_button).to_be_visible(timeout=30000)

        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/api/privacy/me/exports")
        ) as created:
            request_button.click()
        assert created.value.status == 202

        # Whatever state it reaches (pending, running, ready) it is listed.
        expect(page.locator('[data-testid="export-list"] li').first).to_be_visible(timeout=15000)
