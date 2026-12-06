"""E2E: the Legal settings tab with its document reader (#1282).

An item of the by-hand browser pass that no e2e covered. Read-only: the reader only GETs a
document (it never acknowledges one). The reranker-threads row this file also drove is gone
since v0.8.0: the reranker runs in the engine, so there is no torch thread cap to show.

Organization collections, the audit log and legal holds are NOT here: they are managed-edition
surfaces (see ``test_org_privacy_panel.py``), which a community stack cannot render.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect
from privacy_ui import PAGE_READY_MS
from privacy_ui import open_settings_section

pytestmark = pytest.mark.settings


def test_legal_tab_lists_documents_and_the_reader_opens_and_closes(
    authenticated_page: Page,
) -> None:
    page = authenticated_page
    open_settings_section(page, "Legal", exact=True)
    rows = page.locator('[data-testid="legal-doc-list"] .legal-row')
    expect(rows.first).to_be_visible(timeout=PAGE_READY_MS)
    assert rows.count() >= 1

    read = rows.first.get_by_role("button", name="Read")
    read.click()
    # The reader is a dialog stacked above Settings; its fingerprint proves the document loaded.
    fingerprint = page.locator('[data-testid="legal-fingerprint"]')
    expect(fingerprint).to_be_visible(timeout=15000)
    assert (fingerprint.get_attribute("title") or "").strip(), "document has no sha256"
    expect(page.locator('[data-testid="legal-fullscreen-toggle"]')).to_be_visible()

    page.keyboard.press("Escape")
    expect(fingerprint).to_have_count(0)
    # Escape closed only the reader: Settings is still open behind it.
    expect(page.locator(".settings-modal")).to_be_visible()
