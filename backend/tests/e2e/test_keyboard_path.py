"""Keyboard-only path: gallery, upload dialog, file detail, speaker edit (issue #785).

Every step is driven with ``page.keyboard`` only: no ``click()``, no ``fill()``. Axe and
svelte-check cannot see focus order or a control that only answers a mouse, so this is the
check that the path is operable without one (WCAG 2.1.1 Keyboard, 2.4.1 Bypass Blocks).

The upload step opens the dialog and moves between its tabs from the keyboard. It does not
submit a file: the transcript half uses the suite's own diarized recording
(``owned_diarized_transcript_file``), so nothing here writes to dev data.

Run: pytest backend/tests/e2e/test_keyboard_path.py -v
"""

from __future__ import annotations

from typing import Any

import pytest
from form_login import logged_in_storage_state
from playwright.sync_api import Page
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

MAX_TABS = 60


@pytest.fixture(scope="module")
def auth_storage_state(browser: Any, base_url: str):
    """Log in once through the form; every test reuses the stored state."""
    yield from logged_in_storage_state(browser, base_url)


@pytest.fixture
def keyboard_page(browser: Any, auth_storage_state: str):
    context = browser.new_context(
        storage_state=auth_storage_state,
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    page = context.new_page()
    try:
        yield page
    finally:
        page.close()
        context.close()


def _tab_until(page: Page, selector: str) -> None:
    """Press Tab until the element matching ``selector`` holds focus, or fail."""
    for _ in range(MAX_TABS):
        if page.evaluate("(s) => document.activeElement?.matches(s) ?? false", selector):
            return
        page.keyboard.press("Tab")
    pytest.fail(f"{selector!r} is not reachable with Tab within {MAX_TABS} presses")


def _activate(page: Page, selector: str) -> None:
    _tab_until(page, selector)
    page.keyboard.press("Enter")


def test_skip_link_is_first_stop_and_moves_focus_to_main(
    keyboard_page: Page, base_url: str
) -> None:
    """The skip link is the first Tab stop and Enter lands focus in the main landmark."""
    page = keyboard_page
    page.goto(base_url)
    page.wait_for_selector("#main-content", state="attached", timeout=15000)
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement?.classList.contains('skip-link') ?? false")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement?.id") == "main-content"


def test_upload_dialog_opens_and_switches_tabs_by_keyboard(
    keyboard_page: Page, base_url: str
) -> None:
    """Add Media opens the stepper with Enter; its tabs take focus and activate by key."""
    page = keyboard_page
    page.goto(base_url)
    page.wait_for_selector(".upload-btn", timeout=15000)
    _activate(page, ".upload-btn")
    expect(page.locator(".uploader-container")).to_be_visible(timeout=5000)
    tabs = page.locator(".tab-navigation .tab-button")
    expect(tabs).to_have_count(3)
    _activate(page, ".tab-navigation .tab-button:nth-child(2)")
    expect(page.locator("#media-url")).to_be_visible(timeout=5000)
    page.keyboard.press("Escape")
    expect(page.locator(".uploader-container")).to_be_hidden(timeout=5000)


def test_speaker_edit_by_keyboard(
    keyboard_page: Page, base_url: str, owned_diarized_transcript_file: dict[str, Any]
) -> None:
    """From a transcript page, Tab to Edit Speakers, open it, and type into a name field."""
    page = keyboard_page
    page.goto(f"{base_url}/files/{owned_diarized_transcript_file['uuid']}")
    expect(page.locator(".file-detail-page").first).to_be_visible(timeout=15000)
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    _activate(page, ".edit-speakers-button")
    expect(page.locator(".speaker-editor-container")).to_be_visible(timeout=10000)
    _tab_until(page, ".speaker-editor-container input[type=text]")
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.type("Keyboard Speaker")
    focused = page.evaluate("document.activeElement?.value")
    assert focused == "Keyboard Speaker"
    # Not saved: the owned recording is shared by other tests in the session.
