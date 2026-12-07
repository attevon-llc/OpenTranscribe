"""
E2E tests for gallery action buttons (issue #139).

Tests the gallery toolbar buttons in both normal mode and selection mode,
including bulk operations (reprocess, summarize, retry, export, etc.)
against a real running dev environment.

Requirements:
- Dev environment running: ./opentr.sh start dev
- Frontend at localhost:5173, Backend at localhost:5174
- Nothing else: subtitle/bulk-action tests upload and delete their own file

Run:
    pytest backend/tests/e2e/test_gallery_actions.py -v
    DISPLAY=:11 pytest backend/tests/e2e/test_gallery_actions.py -v --headed
"""

from __future__ import annotations

import os
import re
import tempfile
import time
import uuid
from typing import Any

import pytest
import requests

# Absolute import — the e2e dir is not a package, so a relative import breaks
# collection when invoked as `pytest backend/tests/e2e/` from the repo root.
from conftest import COMMITTED_SAMPLE_MEDIA
from conftest import E2E_STORAGE_STATE_PREFIX
from conftest import OWNED_MEDIA_PREFIX
from conftest import TEST_ADMIN_EMAIL
from conftest import TEST_ADMIN_PASSWORD
from conftest import delete_media_file
from conftest import wait_for_stable_completion
from first_run_gate import complete_first_run_wizard
from playwright.sync_api import Page
from playwright.sync_api import expect
from timeouts import APP_SHELL_READY_MS
from timeouts import LOGIN_FORM_READY_MS

from tests.fixtures.mock_llm import HOST_PORT as MOCK_LLM_HOST_PORT

# The `gallery` marker is REGISTERED in e2e/pytest.ini and root CLAUDE.md documents
# `./scripts/e2e/run-e2e.sh -m gallery` as a supported selector — but nothing in the tree
# carried the marker, so the documented command deselected all 333 tests and pytest exited 5
# ("no tests ran") while this file's 52 tests sat here unselected. Module scope, so the whole
# file moves with the selector. test_pytest_config_consistency.py now fails if a registered
# marker selects nothing, so this cannot silently regress.
pytestmark = pytest.mark.gallery

# URLs come from the `base_url` / `backend_url` fixtures in tests/e2e/conftest.py rather than
# module-level constants: a constant is evaluated at import time, so it can never see
# `--base-url` / `--backend-url` and a run aimed at an isolated stack silently drove the LIVE
# stack instead (issue #431).


def _wait_for_gallery_rows(page: Page) -> None:
    """Wait until the gallery has rendered real content (the testid is content-only)."""
    page.wait_for_selector('[data-testid="gallery-files-loaded"]', timeout=APP_SHELL_READY_MS)


def _click_select_all_and_verify(page: Page) -> None:
    """Click `.select-all-btn` and confirm it actually selected something.

    `fetchFiles()` (+page.svelte) calls `resetPagination()` — clearing `files` to
    `[]` — on EVERY refetch, and a refetch can be triggered mid-test by another
    concurrent client's upload/delete (websocket-driven refresh) on this shared dev
    stack. Under the full parallel suite (3 xdist workers, all uploading/deleting
    concurrently) this window reopens often enough that a single click-then-check
    is not reliable: `.select-all-btn` silently selects nothing if clicked while
    `files` is momentarily empty (`stores/gallery.ts`'s `selectAllFiles()` reads
    `size === length`, and 0 === 0 selects nothing). Retry the click itself, not
    just the read — a stale click's result does not un-stale by waiting longer.
    """
    delete_btn = page.locator(".delete-btn")
    for attempt in range(5):
        page.click(".select-all-btn")
        # Kept (issue #431): callers read the resulting selection through
        # `is_disabled()` / `text_content()` snapshots, which cannot auto-wait for
        # the selection store to propagate to the toolbar.
        page.wait_for_timeout(500)
        text = delete_btn.text_content() or ""
        numbers = re.findall(r"\d+", text)
        if numbers and int(numbers[0]) > 0:
            return
        if attempt < 4:
            # Selected nothing — the file list was momentarily empty. Undo the
            # (no-op) toggle state and wait for a real render before retrying.
            page.wait_for_timeout(500)
    text = delete_btn.text_content() or ""
    raise AssertionError(
        f"select-all selected nothing after 5 attempts (delete button: {text!r}) — "
        f"the gallery's file list kept being empty at click time"
    )


def _assert_zip_of(download: Any, extension: str) -> None:
    """Assert a gallery export download is a ZIP whose entries match `extension`.

    Bulk export always produces a presigned ZIP (even for one file) since the
    download-architecture rollout — see /api/files/bulk-export/prepare.
    """
    import zipfile

    assert download.suggested_filename.endswith(".zip"), (
        f"Expected a .zip archive, got: {download.suggested_filename}"
    )
    with tempfile.NamedTemporaryFile(suffix=".zip") as tmp:
        download.save_as(tmp.name)
        with zipfile.ZipFile(tmp.name) as archive:
            names = archive.namelist()
            assert names, "Export ZIP is empty"
            wrong = [n for n in names if not n.endswith(extension)]
            assert not wrong, f"Expected only {extension} entries, got: {names}"


# ---------------------------------------------------------------------------
# Session-scoped auth: login ONCE, reuse cookies for all tests
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def auth_storage_state(browser, base_url: str, api_token: str):
    """Login once and save browser storage state for reuse across all tests.

    Depends on ``api_token`` (not for the token itself, but to reuse the login it
    already performed) purely to dismiss the FirstRunWizard first — see
    ``api_token``'s docstring. On an untouched account the wizard opens a
    `BaseModal` on first authenticated page load whose backdrop intercepts every
    click, including the `.select-btn` / `.upload-btn` this suite's tests drive.
    """
    fd, state_file = tempfile.mkstemp(prefix=E2E_STORAGE_STATE_PREFIX, suffix=".json")
    try:
        os.close(fd)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            ignore_https_errors=True,
        )
        page = context.new_page()
        page.goto(base_url)
        page.wait_for_selector("#email", timeout=LOGIN_FORM_READY_MS)
        page.fill("#email", TEST_ADMIN_EMAIL)
        page.fill("#password", TEST_ADMIN_PASSWORD)
        page.click("button[type=submit]")
        # Wait for gallery to load (confirms login succeeded). NOT a `.file-card` wait:
        # this fixture's only contract is "logged in and the gallery chrome rendered" —
        # requiring a file card here made every consumer implicitly depend on the dev
        # library being non-empty, which is exactly the ambient-data assumption this
        # module's other fixtures (`api_owned_file_uuid`) exist to avoid. An empty
        # `--fresh` instance has zero file cards until a test uploads its own.
        page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)

        context.storage_state(path=state_file)
        page.close()
        context.close()

        yield state_file
    finally:
        if os.path.exists(state_file):
            os.unlink(state_file)


@pytest.fixture
def gallery_page(browser, auth_storage_state: str, base_url: str):
    """Create a new page with pre-authenticated cookies and navigate to gallery."""
    context = browser.new_context(
        storage_state=auth_storage_state,
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    page = context.new_page()
    page.goto(base_url)
    # Already authenticated via stored cookies, just wait for gallery. See
    # `auth_storage_state` above for why this no longer waits on a file card.
    page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)
    yield page
    page.close()
    context.close()


@pytest.fixture(scope="module")
def api_token(backend_url: str) -> str:
    """Get an API token once for the entire module.

    Also dismisses the FirstRunWizard (same pattern as
    ``test_visual_regression.py``'s ``api_token`` fixture): it mounts
    unconditionally in the root layout and, on an account that has never
    completed it — true of a brand-new empty/`--fresh` admin — opens a
    `BaseModal` on first authenticated page load whose backdrop intercepts every
    click. There is no localStorage/query-param gate to suppress it with; its
    visibility is server-derived from `SystemSettings`, so the only way to keep
    it from appearing is to call the same completion endpoint the UI's own skip
    button calls. Idempotent — safe even if already completed.
    """
    resp = requests.post(
        f"{backend_url}/api/auth/token",
        data={"username": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    assert resp.status_code == 200, f"API login failed: {resp.status_code}"
    token = str(resp.json()["access_token"])
    complete_first_run_wizard(backend_url, token)
    return token


@pytest.fixture(scope="module")
def api_owned_file_uuid(api_token: str, backend_url: str):
    """UUID of a completed file this module OWNS, deleted on teardown.

    Previously ``_get_completed_file_uuid`` sorted the gallery by ``upload_time
    desc`` — actively preferring the newest file, i.e. exactly the kind of
    `e2e-owned-*` upload another xdist worker was about to delete mid-test
    (MinIO NoSuchKey). This inlines the same upload/wait/delete contract
    ``owned_media_factory`` uses, module-scoped so the five subtitle/bulk-action
    call sites below share one upload instead of re-uploading per test.
    """
    if not COMMITTED_SAMPLE_MEDIA.exists():  # the fixture is tracked
        pytest.skip(f"missing media fixture {COMMITTED_SAMPLE_MEDIA}")
    headers = {"Authorization": f"Bearer {api_token}"}
    name = f"{OWNED_MEDIA_PREFIX}{uuid.uuid4().hex[:8]}{COMMITTED_SAMPLE_MEDIA.suffix}"
    with COMMITTED_SAMPLE_MEDIA.open("rb") as fh:
        resp = requests.post(
            f"{backend_url}/api/files",
            headers=headers,
            files={"file": (name, fh, "audio/wav")},
            timeout=300,
        )
    assert resp.status_code == 200, f"Upload failed: {resp.status_code} {resp.text[:300]}"
    file_uuid = str(resp.json()["uuid"])
    try:
        status = wait_for_stable_completion(backend_url, api_token, file_uuid)
        assert status == "completed", f"uploaded fixture never completed (status={status})"
        yield file_uuid
    finally:
        delete_media_file(backend_url, api_token, file_uuid)


#: Statuses the backend considers "work in flight", i.e. the states Cancel Processing
#: exists to act on. Named rather than inlined so the test and any future sibling agree,
#: and so a new pipeline state is a one-line change instead of a silent miss.
_ACTIVE_PIPELINE_STATUSES = frozenset({"pending", "processing", "orphaned"})

#: How many stable (before == after) readings to attempt before declaring the library too
#: churny to judge. Three: a sibling worker's upload takes far longer than one loop.
_CANCEL_MENU_ATTEMPTS = 3

#: Budget for the process dropdown to open or close. Generous because the e2e phase runs 3
#: browser workers against one backend; short enough that a menu that never appears fails
#: with a clear message rather than burning the 30s default on a wrong assumption.
_MENU_STATE_MS = 10_000


# ---------------------------------------------------------------------------
# Normal Mode Button Tests
# ---------------------------------------------------------------------------
class TestNormalModeButtons:
    """Tests for the gallery action buttons in normal (non-selecting) mode."""

    def test_add_media_button_visible(self, gallery_page: Page) -> None:
        """Add Media button should be visible in the gallery header."""
        btn = gallery_page.locator(".upload-btn")
        expect(btn).to_be_visible(timeout=5000)
        expect(btn).to_contain_text("Add Media")

    def test_add_media_button_has_tooltip(self, gallery_page: Page) -> None:
        """Add Media button should have a descriptive tooltip."""
        btn = gallery_page.locator(".upload-btn")
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_add_media_opens_upload_dialog(self, gallery_page: Page) -> None:
        """Clicking Add Media should open the upload dialog."""
        gallery_page.click(".upload-btn")
        dialog = gallery_page.locator("[role=dialog], .modal-backdrop, .upload-modal")
        expect(dialog.first).to_be_visible(timeout=5000)

    def test_collections_button_visible(self, gallery_page: Page) -> None:
        """Collections button should be visible."""
        btn = gallery_page.locator(".collections-btn")
        expect(btn).to_be_visible(timeout=5000)
        expect(btn).to_contain_text("Collections")

    def test_collections_button_has_tooltip(self, gallery_page: Page) -> None:
        """Collections button should have a descriptive tooltip."""
        btn = gallery_page.locator(".collections-btn")
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_select_button_visible(self, gallery_page: Page) -> None:
        """Select Files button should be visible."""
        btn = gallery_page.locator(".select-btn")
        expect(btn).to_be_visible(timeout=5000)
        expect(btn).to_contain_text("Select")

    def test_select_button_has_tooltip(self, gallery_page: Page) -> None:
        """Select Files button should have a descriptive tooltip."""
        btn = gallery_page.locator(".select-btn")
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_select_enters_selection_mode(self, gallery_page: Page) -> None:
        """Clicking Select should switch to selection mode buttons."""
        gallery_page.click(".select-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        expect(gallery_page.locator(".select-all-btn")).to_be_visible(timeout=5000)
        expect(gallery_page.locator(".process-btn")).to_be_visible(timeout=5000)
        expect(gallery_page.locator(".organize-btn")).to_be_visible(timeout=5000)
        expect(gallery_page.locator(".delete-btn")).to_be_visible(timeout=5000)
        # Scoped to `.gallery-action-buttons`, not a bare `.cancel-btn` — issue #752's
        # upload tray (`UploadProgress.svelte`) declares its own unscoped `.cancel-btn`
        # too (see gallery/CLAUDE.md §13.17-equivalent note), and an unscoped locator
        # here would become a Playwright strict-mode violation the moment that tray is
        # visible on the page (e.g. an in-flight upload left over from another test).
        expect(gallery_page.locator(".gallery-action-buttons .cancel-btn")).to_be_visible(
            timeout=5000
        )

    def test_normal_buttons_not_visible_when_selecting(self, gallery_page: Page) -> None:
        """Normal mode buttons should disappear when entering selection mode."""
        gallery_page.click(".select-btn")
        gallery_page.wait_for_selector(".select-all-btn", timeout=5000)
        expect(gallery_page.locator(".upload-btn")).not_to_be_visible(timeout=3000)
        expect(gallery_page.locator(".collections-btn")).not_to_be_visible(timeout=3000)

    def test_sort_and_view_controls_visible(self, gallery_page: Page) -> None:
        """Sort dropdown, view toggle, and count chip should be visible, unconditionally.

        Issue #747 restructured the toolbar into two rows: sort/view-toggle live in row 2's
        right-hand group, count chip + select/selection tools in row 2's left-hand group —
        `.gallery-header-right` no longer exists (it was row 1's normal-mode group in the old
        single-row layout, gated on `files.length > 0`; the new row 2 is deliberately NEVER
        gated on file count — see gallery/CLAUDE.md).

        Budget is the shared app-shell one even though `gallery_page` has already waited on
        `.gallery-action-buttons`, so the shell is provably up by the time this runs and 5 s
        "ought to be enough". That is exactly the reasoning that produced 5000/10000/15000/
        30000 for these three selectors across 23 sites: each local shortening is individually
        plausible and collectively is the drift. The only thing a shorter budget buys is a
        faster *failure*, and under the full gate (48 pytest workers, 3 Playwright workers,
        one backend) a sub-30 s wait on a shell landmark measures machine load rather than
        the page. See tests/e2e/timeouts.py.
        """
        expect(gallery_page.locator(".toolbar-row-bottom .toolbar-row-right")).to_be_visible(
            timeout=APP_SHELL_READY_MS
        )
        expect(gallery_page.locator(".sort-dropdown")).to_be_visible(timeout=5000)
        expect(gallery_page.locator(".count-chip")).to_be_visible(timeout=5000)


# ---------------------------------------------------------------------------
# Selection Mode Button Tests
# ---------------------------------------------------------------------------
class TestSelectionModeButtons:
    """Tests for selection mode toolbar buttons."""

    @pytest.fixture(autouse=True)
    def enter_selection_mode(self, gallery_page: Page, api_owned_file_uuid: str):
        """Enter selection mode once the gallery lists the module's owned file."""
        _wait_for_gallery_rows(gallery_page)
        gallery_page.click(".select-btn")
        gallery_page.wait_for_selector(".select-all-btn", timeout=5000)
        self.page = gallery_page
        yield

    def test_select_all_button_visible_and_has_tooltip(self) -> None:
        """Select All button should be visible with a tooltip."""
        btn = self.page.locator(".select-all-btn")
        expect(btn).to_be_visible()
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_select_all_toggles_all_files(self) -> None:
        """Clicking Select All should select all files, clicking again deselects."""
        btn = self.page.locator(".select-all-btn")

        # Click to select all — see `_click_select_all_and_verify` for why this
        # retries rather than a bare click-then-check.
        _click_select_all_and_verify(self.page)
        text_after_select = btn.text_content() or ""
        assert "deselect" in text_after_select.lower() or "all" in text_after_select.lower()

        # Click again to deselect
        btn.click()
        # Kept for the same reason as above: one-shot `text_content()` read (issue #431).
        self.page.wait_for_timeout(500)
        text_after_deselect = btn.text_content() or ""
        assert "select" in text_after_deselect.lower()

    def test_process_dropdown_visible_and_has_tooltip(self) -> None:
        """Process dropdown button should be visible with a tooltip."""
        btn = self.page.locator(".process-btn")
        expect(btn).to_be_visible()
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_process_dropdown_opens(self) -> None:
        """Clicking Process should open dropdown with action items."""
        self.page.click(".process-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        menu = self.page.locator(".dropdown-menu")
        expect(menu).to_be_visible(timeout=3000)

        # Assert by label, not raw count — counts silently break when actions
        # are added (e.g. Redact arrived with the content-redaction feature).
        items = menu.locator(".dropdown-item")
        labels = [items.nth(i).inner_text().strip() for i in range(items.count())]
        for expected in (
            "Reprocess",
            "Summarize",
            "Redact",
            "Retry Failed",
            "Speaker ID",
            "Cancel Processing",
        ):
            assert any(expected.lower() in lbl.lower() for lbl in labels), (
                f"Process dropdown missing '{expected}'. Items: {labels}"
            )

    def test_process_dropdown_items_have_tooltips(self) -> None:
        """Each Process dropdown item should have a tooltip."""
        self.page.click(".process-btn")
        # Kept (issue #431): the loop below drives `items.count()`, a snapshot that
        # returns 0 rather than waiting for the menu to render.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        items = menu.locator(".dropdown-item")
        item_count = items.count()
        assert item_count > 0, "no Process dropdown items found to check tooltips on"
        for i in range(item_count):
            title = items.nth(i).get_attribute("title")
            assert title is not None and len(title) > 10, f"Dropdown item {i} missing tooltip"

    def test_process_items_disabled_when_no_selection(self) -> None:
        """All process dropdown items should be disabled when no files selected."""
        self.page.click(".process-btn")
        # Kept (issue #431): `items.count()` / `is_disabled()` below are snapshots that
        # cannot auto-wait for the menu to render.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        items = menu.locator(".dropdown-item")
        item_count = items.count()
        assert item_count > 0, "no Process dropdown items found to check disabled state on"
        for i in range(item_count):
            assert items.nth(i).is_disabled(), f"Item {i} should be disabled with no files selected"

    def test_organize_dropdown_visible_and_has_tooltip(self) -> None:
        """Organize dropdown button should be visible with a tooltip."""
        btn = self.page.locator(".organize-btn")
        expect(btn).to_be_visible()
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_organize_dropdown_opens(self) -> None:
        """Clicking Organize should open a dropdown offering each organize action."""
        self.page.click(".organize-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        menu = self.page.locator(".dropdown-menu")
        expect(menu).to_be_visible(timeout=3000)

        # Assert WHICH actions are offered, not how many. A bare count == 4 failed the
        # moment Tags was added to this menu, and a count cannot distinguish "the export
        # actions are present" from "there are four of something". Naming them makes the
        # failure message say what is actually missing.
        for label in ("Collection", "Tags", "SRT", "WebVTT", "Text"):
            expect(menu.locator(".dropdown-item", has_text=label)).to_have_count(1, timeout=3000)

    def test_organize_dropdown_items_have_tooltips(self) -> None:
        """Each Organize dropdown item should have a tooltip."""
        self.page.click(".organize-btn")
        # Kept (issue #431): the loop below drives `items.count()`, a snapshot that
        # returns 0 rather than waiting for the menu to render.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        items = menu.locator(".dropdown-item")
        item_count = items.count()
        assert item_count > 0, "no Organize dropdown items found to check tooltips on"
        for i in range(item_count):
            title = items.nth(i).get_attribute("title")
            assert title is not None and len(title) > 10, f"Organize item {i} missing tooltip"

    def test_delete_button_visible_and_has_tooltip(self) -> None:
        """Delete button should be visible with a tooltip."""
        btn = self.page.locator(".delete-btn")
        expect(btn).to_be_visible()
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_delete_shows_zero_count_with_no_selection(self) -> None:
        """Delete button should show '0' when no files are checked."""
        btn = self.page.locator(".delete-btn")
        text = btn.text_content() or ""
        numbers = re.findall(r"\d+", text)
        assert numbers and int(numbers[0]) == 0, (
            f"Delete button should show 0 count with no selection, got: {text}"
        )

    def test_cancel_button_visible_and_has_tooltip(self) -> None:
        """Cancel (X) button should be visible with a tooltip.

        Scoped to ``.gallery-action-buttons`` for the same reason as the locator
        at :308 — ``.cancel-btn`` is not unique in this app. #752 namespaced the
        upload tray's copy to ``.upload-tray-cancel-btn``, but
        ``FileHeader.svelte`` still declares a bare ``.cancel-btn``, so an
        unscoped locator here is a latent ambiguity rather than a resolved one.
        """
        btn = self.page.locator(".gallery-action-buttons .cancel-btn")
        expect(btn).to_be_visible()
        title = btn.get_attribute("title")
        assert title is not None and len(title) > 10

    def test_cancel_exits_selection_mode(self) -> None:
        """Clicking Cancel should return to normal mode."""
        self.page.click(".gallery-action-buttons .cancel-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        expect(self.page.locator(".upload-btn")).to_be_visible(timeout=5000)
        expect(self.page.locator(".select-btn")).to_be_visible(timeout=5000)

    def test_dropdown_closes_on_outside_click(self) -> None:
        """Dropdowns should close when clicking outside."""
        self.page.click(".process-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        expect(self.page.locator(".dropdown-menu")).to_be_visible()

        # Top-left corner of the toolbar's own padding — issue #747 put a search
        # input at the start of row 1, but it starts flush after the container's
        # padding, so (5, 5) still lands in dead padding space rather than the
        # input itself.
        self.page.locator(".gallery-toolbar").click(position={"x": 5, "y": 5})
        # Same here — to_have_count(0) polls until the menu is gone (issue #431).
        expect(self.page.locator(".dropdown-menu")).to_have_count(0, timeout=3000)

    def test_opening_one_dropdown_closes_other(self) -> None:
        """Opening Process dropdown should close Organize, and vice versa."""
        self.page.click(".process-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        expect(self.page.locator(".dropdown-menu")).to_have_count(1)

        self.page.click(".organize-btn")
        # Same here (issue #431).
        expect(self.page.locator(".dropdown-menu")).to_have_count(1)

        menu = self.page.locator(".dropdown-menu")
        expect(menu.locator(".dropdown-item").first).to_contain_text("Collection")

    def test_toolbar_does_not_overflow_header(self) -> None:
        """Neither toolbar row's left group should extend past its own right group.

        Issue #747 restructured the toolbar into two independent rows — row 1
        (search / primary actions) and row 2 (count chip + selection tools / sort +
        view toggle) — so there is no longer a single `.gallery-header-left` /
        `.gallery-header-right` pair to compare; each row can independently overflow.
        Neither row is gated on `files.length` any more (that was the old
        `.gallery-header-right` gate — see gallery/CLAUDE.md), but a refetch can still
        transiently clear `files` to `[]` mid-test (`fetchFiles()` calls
        `resetPagination()`, and a refetch can be triggered by another concurrent
        client's upload/delete on this shared dev stack). Read all four boxes
        together (never split across separate `.bounding_box()` calls straddling
        different renders) and retry a few times rather than treating one `None`
        reading as the final answer.
        """
        boxes = None
        for _ in range(10):
            boxes = self.page.evaluate(
                """() => {
                    const rows = ['toolbar-row-top', 'toolbar-row-bottom'].map((cls) => {
                        const row = document.querySelector('.' + cls);
                        const left = row ? row.querySelector('.toolbar-row-left') : null;
                        const right = row ? row.querySelector('.toolbar-row-right') : null;
                        return {
                            left: left ? left.getBoundingClientRect() : null,
                            right: right ? right.getBoundingClientRect() : null,
                        };
                    });
                    return { top: rows[0], bottom: rows[1] };
                }"""
            )
            if all(boxes[row]["left"] and boxes[row]["right"] for row in ("top", "bottom")):
                break
            self.page.wait_for_timeout(300)
        assert boxes is not None
        for row_name in ("top", "bottom"):
            left_box = boxes[row_name]["left"]
            right_box = boxes[row_name]["right"]
            assert left_box and right_box, (
                f"toolbar-row-{row_name}'s left/right sections not found (or not "
                "rendered) to check overflow on"
            )
            assert left_box["x"] + left_box["width"] <= right_box["x"] + 5, (
                f"toolbar-row-{row_name}: left group overflows into the right group"
            )


# ---------------------------------------------------------------------------
# Bulk Action Integration Tests (with file selection)
# ---------------------------------------------------------------------------
class TestBulkActions:
    """Tests for bulk actions with actual file selection and backend interaction."""

    @pytest.fixture(autouse=True)
    def setup_selection(self, gallery_page: Page, api_token: str, api_owned_file_uuid: str):
        """Enter selection mode; select-all needs the module's owned file to exist."""
        self.page = gallery_page
        self.token = api_token
        _wait_for_gallery_rows(gallery_page)
        gallery_page.click(".select-btn")
        gallery_page.wait_for_selector(".select-all-btn", timeout=5000)
        yield

    def _select_all_files(self) -> None:
        """Select all files in the gallery — see `_click_select_all_and_verify`."""
        _click_select_all_and_verify(self.page)

    def test_process_reprocess_enabled_with_selection(self) -> None:
        """Reprocess should be enabled when completed files are selected."""
        self._select_all_files()
        self.page.click(".process-btn")
        # Kept (issue #431): `is_disabled()` below is a snapshot — no auto-wait.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        reprocess_item = menu.locator(".dropdown-item").first
        assert not reprocess_item.is_disabled(), (
            "Reprocess should be enabled when completed files are selected"
        )

    def test_process_summarize_enabled_with_selection(self) -> None:
        """Summarize should be enabled when completed files are selected."""
        self._select_all_files()
        self.page.click(".process-btn")
        # Kept (issue #431): `is_disabled()` below is a snapshot — no auto-wait.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        summarize_item = menu.locator(".dropdown-item").nth(1)
        assert not summarize_item.is_disabled(), (
            "Summarize should be enabled when completed files are selected"
        )

    def _active_pipeline_statuses(self, backend_url: str) -> list[str]:
        """Which active-pipeline states the user's library currently holds, per the API.

        ``page_size`` is capped at 100 by the endpoint (measured: 200 is a 422), and the
        payload is ``{"items": [...], "total": N, ...}`` — NOT a bare list and not
        ``files``. Both were got wrong on the first attempt at this, and either mistake
        yields an empty list, i.e. a confident wrong expectation.
        """
        resp = requests.get(
            f"{backend_url}/api/files",
            params={"page": 1, "page_size": 100},
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=30,
        )
        assert resp.status_code == 200, (
            f"could not read file statuses: {resp.status_code} {resp.text[:200]}"
        )
        payload = resp.json()
        items = payload["items"]
        assert items, (
            "the gallery reports no files, so 'select all' selected nothing and this "
            "assertion would hold vacuously"
        )
        return sorted(
            {
                str(f.get("status"))
                for f in items
                if str(f.get("status")) in _ACTIVE_PIPELINE_STATUSES
            }
        )

    def test_process_cancel_processing_tracks_whether_anything_is_processing(
        self, backend_url: str
    ) -> None:
        """Cancel Processing is enabled exactly when the selection contains active work.

        ⚠️ This used to assert ``is_disabled()`` unconditionally after
        ``_select_all_files()``, reasoning that the dev library holds completed files.
        That is the data-dependence trap ``backend/tests/CLAUDE.md`` documents: the
        selection is *every file in the gallery*, so the stated precondition ("no
        processing files selected") was hoped for, never established.

        And the thing that breaks it is not the developer's data — it is **this suite**.
        The e2e phase runs 3 xdist workers and several of them upload fixtures, so a
        sibling worker's file is routinely mid-pipeline while this test selects all.
        Measured 2026-09-08: the item was correctly ENABLED and the gate reported a
        product failure for correct behaviour.

        Deriving the expectation from the API is strictly stronger than the original — it
        asserts BOTH branches of the enable rule instead of only the one that happened to
        hold — and the oracle is the API's status field, never the UI under test.

        ⚠️ Bounded retry, not a single read: a sibling upload can COMPLETE between the
        API read and the menu snapshot, which would make a strict assertion flaky in the
        opposite direction. The loop requires the library to be in the same state either
        side of the snapshot; it fails loudly if it never settles, rather than skipping.
        """
        self._select_all_files()

        # Obtain ONE reading the library did not change underneath, then judge it below.
        # The loop only gathers evidence; every assertion is unconditional and outside it,
        # so an exhausted loop cannot exit green.
        stable: tuple[list[str], bool] | None = None
        seen: list[str] = []
        for _ in range(_CANCEL_MENU_ATTEMPTS):
            before = self._active_pipeline_statuses(backend_url)

            # ⚠️ `.process-btn` TOGGLES. On a retry the menu may still be open from the
            # previous iteration, so clicking again CLOSES it and `is_disabled()` then waits
            # 30s for an item that is not there. That is not hypothetical — it is how the
            # first version of this loop failed the 2026-09-08 gate. Drive to a known state
            # instead of assuming one.
            menu = self.page.locator(".dropdown-menu")
            if menu.is_visible():
                self.page.keyboard.press("Escape")
                menu.wait_for(state="hidden", timeout=_MENU_STATE_MS)
            self.page.click(".process-btn")
            menu.wait_for(state="visible", timeout=_MENU_STATE_MS)
            # Select by text, not index — positional locators break when items are added
            cancel_item = menu.locator(".dropdown-item", has_text="Cancel Processing")
            cancel_item.wait_for(state="visible", timeout=_MENU_STATE_MS)
            # Kept (issue #431): `is_disabled()` below is a snapshot — no auto-wait.
            disabled = cancel_item.is_disabled()

            after = self._active_pipeline_statuses(backend_url)
            seen.append(f"before={before} menu_disabled={disabled} after={after}")
            if before == after:
                stable = (before, disabled)
                break

            # The library changed under us; close the menu deterministically (the next
            # iteration re-opens it) and take a fresh pair.
            self.page.keyboard.press("Escape")
            menu.wait_for(state="hidden", timeout=_MENU_STATE_MS)

        assert stable is not None, (
            "file statuses kept changing across every attempt, so this test never observed "
            "a stable library to judge the menu against. That is a harness/environment "
            "finding, not a verdict about the product:\n  " + "\n  ".join(seen)
        )

        active, disabled = stable
        if active:
            assert not disabled, (
                "Cancel Processing must be ENABLED — the selection includes files in "
                f"{active}, which is exactly the work that command cancels"
            )
        else:
            assert disabled, (
                "Cancel Processing must be DISABLED — no selected file is in an active "
                "pipeline state, so there is nothing to cancel"
            )

    def test_process_speaker_id_enabled_with_selection(self) -> None:
        """Speaker ID should be enabled when completed files are selected."""
        self._select_all_files()
        self.page.click(".process-btn")
        # Kept (issue #431): `is_disabled()` below is a snapshot — no auto-wait.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        speaker_item = menu.locator(".dropdown-item").nth(3)
        assert not speaker_item.is_disabled(), (
            "Speaker ID should be enabled when completed files are selected"
        )

    def test_delete_count_updates_with_selection(self) -> None:
        """Delete button count should update when files are selected."""
        self._select_all_files()
        delete_btn = self.page.locator(".delete-btn")
        text = delete_btn.text_content() or ""
        numbers = re.findall(r"\d+", text)
        assert numbers and int(numbers[0]) > 0, (
            f"Delete button should show non-zero count after selecting files, got: {text}"
        )

    def test_export_srt_via_api(
        self, api_owned_file_uuid: str, api_token: str, backend_url: str
    ) -> None:
        """SRT export should return valid subtitle content via the backend API."""
        file_uuid = api_owned_file_uuid
        resp = requests.get(
            f"{backend_url}/api/files/{file_uuid}/subtitles",
            headers={"Authorization": f"Bearer {api_token}"},
            params={"subtitle_format": "srt"},
            timeout=30,
        )
        assert resp.status_code == 200, f"SRT export failed: {resp.status_code} {resp.text[:200]}"
        assert "-->" in resp.text, "SRT content should contain --> timestamps"
        assert len(resp.text) > 50, "SRT content should not be empty"

    def test_export_webvtt_via_api(
        self, api_owned_file_uuid: str, api_token: str, backend_url: str
    ) -> None:
        """WebVTT export should return valid subtitle content."""
        file_uuid = api_owned_file_uuid
        resp = requests.get(
            f"{backend_url}/api/files/{file_uuid}/subtitles",
            headers={"Authorization": f"Bearer {api_token}"},
            params={"subtitle_format": "webvtt"},
            timeout=30,
        )
        assert resp.status_code == 200, (
            f"WebVTT export failed: {resp.status_code} {resp.text[:200]}"
        )
        assert "WEBVTT" in resp.text, "WebVTT content should start with WEBVTT header"
        assert "-->" in resp.text, "WebVTT content should contain --> timestamps"

    def test_export_txt_via_api(
        self, api_owned_file_uuid: str, api_token: str, backend_url: str
    ) -> None:
        """TXT export should return plain text transcript content."""
        file_uuid = api_owned_file_uuid
        resp = requests.get(
            f"{backend_url}/api/files/{file_uuid}/subtitles",
            headers={"Authorization": f"Bearer {api_token}"},
            params={"subtitle_format": "txt"},
            timeout=30,
        )
        assert resp.status_code == 200, f"TXT export failed: {resp.status_code} {resp.text[:200]}"
        assert len(resp.text) > 50, "TXT content should not be empty"

    def test_export_srt_via_ui(self) -> None:
        """Clicking Export SRT in the Organize dropdown should trigger a download."""
        self._select_all_files()
        self.page.click(".organize-btn")

        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        # Selected by TEXT, not .nth(): positional selectors silently retarget when a menu
        # item is inserted above them, which is exactly how this test came to click Tags.
        menu = self.page.locator(".dropdown-menu")
        srt_btn = menu.locator(".dropdown-item", has_text="SRT")
        expect(srt_btn).to_have_count(1)

        with self.page.expect_download(timeout=30000) as download_info:
            srt_btn.click()
        download = download_info.value
        # Bulk export always delivers a presigned ZIP (download-architecture
        # rollout, commit c40c9a8) — verify the archive holds .srt entries.
        _assert_zip_of(download, ".srt")

    def test_export_webvtt_via_ui(self) -> None:
        """Clicking Export WebVTT should trigger a download."""
        self._select_all_files()
        self.page.click(".organize-btn")

        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        # Selected by TEXT, not .nth() — see test_export_srt_via_ui.
        menu = self.page.locator(".dropdown-menu")
        webvtt_btn = menu.locator(".dropdown-item", has_text="WebVTT")
        expect(webvtt_btn).to_have_count(1)

        with self.page.expect_download(timeout=30000) as download_info:
            webvtt_btn.click()
        download = download_info.value
        # ZIP of .vtt files (bulk export always zips; 'webvtt' format -> .vtt)
        _assert_zip_of(download, ".vtt")

    def test_export_txt_via_ui(self) -> None:
        """Clicking Export Text should trigger a download."""
        self._select_all_files()
        self.page.click(".organize-btn")

        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        # Selected by TEXT, not .nth() — see test_export_srt_via_ui.
        menu = self.page.locator(".dropdown-menu")
        txt_btn = menu.locator(".dropdown-item", has_text="Text")
        expect(txt_btn).to_have_count(1)

        with self.page.expect_download(timeout=30000) as download_info:
            txt_btn.click()
        download = download_info.value
        _assert_zip_of(download, ".txt")

    def test_bulk_reprocess_shows_confirmation(self) -> None:
        """Clicking Reprocess should show a confirmation dialog."""
        self._select_all_files()
        self.page.click(".process-btn")
        # Kept (issue #431): the next statement is a positional `.first.click()`, so the
        # menu items must be rendered in their final order before it fires — an index
        # resolved mid-render would click the wrong action.
        self.page.wait_for_timeout(300)
        menu = self.page.locator(".dropdown-menu")
        menu.locator(".dropdown-item").first.click()

        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        modal = self.page.locator("[role=dialog]")
        expect(modal).to_be_visible(timeout=5000)

    def test_add_to_collection_via_organize(self) -> None:
        """Add to Collection in Organize dropdown should trigger the collection dialog."""
        self._select_all_files()
        self.page.click(".organize-btn")

        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        menu = self.page.locator(".dropdown-menu")
        add_btn = menu.locator(".dropdown-item").first
        expect(add_btn).to_contain_text("Collection")
        add_btn.click()

        # Same for the dialog assertion below (issue #431).
        dialog = self.page.locator("[role=dialog], .modal-backdrop")
        expect(dialog.first).to_be_visible(timeout=5000)

    def test_bulk_delete_removes_selected_files(
        self, owned_media_factory: Any, api_token: str, backend_url: str
    ) -> None:
        """Selecting two owned files, confirming Delete, removes both from the
        gallery DOM and from the backend.

        Uses ``owned_media_factory`` directly (not the shared ``owned_media_file``
        fixture used by ``TestEndToEndProcessing``) so two files can be uploaded and
        bulk-deleted together. The autouse ``setup_selection`` fixture already
        entered selection mode before these files existed, so the page is reloaded
        to pick them up and selection mode is re-entered. Deleting them here is not
        a data-hygiene violation of the ``owned_media_factory`` contract: its
        teardown calls ``delete_media_file``, which treats a 404 from an
        already-deleted file as success (see ``e2e/conftest.py``), so there is no
        double-delete error either way.
        """
        file1 = owned_media_factory(api_token)
        file2 = owned_media_factory(api_token)
        name1 = file1["filename"]
        name2 = file2["filename"]

        self.page.reload()
        self.page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)
        self.page.click(".select-btn")
        self.page.wait_for_selector(".select-all-btn", timeout=5000)

        card1 = self.page.locator(".file-card", has_text=name1)
        card2 = self.page.locator(".file-card", has_text=name2)
        expect(card1).to_be_visible(timeout=15000)
        expect(card2).to_be_visible(timeout=15000)

        # The checkbox is visually replaced by a `.checkmark` overlay (custom styled
        # checkbox), which intercepts pointer events on the input itself — click the
        # `.file-selector` label instead, exactly as a real user would.
        card1.locator(".file-selector").click()
        card2.locator(".file-selector").click()

        delete_btn = self.page.locator(".delete-btn")
        delete_text = delete_btn.text_content() or ""
        numbers = re.findall(r"\d+", delete_text)
        assert numbers and int(numbers[0]) == 2, (
            f"Expected 2 files selected before delete, got: {delete_text}"
        )

        delete_btn.click()

        # ConfirmationModal (routes/+page.svelte) renders a BaseModal `role=alertdialog` (danger variant)
        # whose confirm button is
        # `[data-testid="confirm-dialog-confirm"]`.
        dialog = self.page.locator("[role=alertdialog]")
        expect(dialog).to_be_visible(timeout=5000)
        dialog.locator('[data-testid="confirm-dialog-confirm"]').click()

        expect(card1).to_have_count(0, timeout=15000)
        expect(card2).to_have_count(0, timeout=15000)

        for file_uuid in (file1["uuid"], file2["uuid"]):
            resp = requests.get(
                f"{backend_url}/api/files/{file_uuid}",
                headers={"Authorization": f"Bearer {api_token}"},
                timeout=30,
            )
            assert resp.status_code == 404, (
                f"Expected file {file_uuid} gone after bulk delete, got {resp.status_code}"
            )


# ---------------------------------------------------------------------------
# API-Level Bulk Action Tests (no browser needed)
# ---------------------------------------------------------------------------
class TestBulkActionAPI:
    """Test the backend bulk-action endpoint directly for new actions."""

    def test_bulk_summarize_action(
        self, owned_media_file: dict[str, Any], api_token: str, backend_url: str
    ) -> None:
        """POST /files/management/bulk-action with action=summarize for a completed file.

        Uses the class-owned upload: summarize WRITES ``summary_data`` onto whatever
        file it is given, so pointing it at an ambient recording is the same
        data-hygiene violation as the reprocess tests (issue #541).
        """
        file_uuid = owned_media_file["uuid"]
        resp = requests.post(
            f"{backend_url}/api/files/management/bulk-action",
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            json={"file_uuids": [file_uuid], "action": "summarize"},
            timeout=30,
        )
        assert resp.status_code == 200, (
            f"Bulk summarize failed: {resp.status_code} {resp.text[:300]}"
        )
        results: list[dict[str, Any]] = resp.json()
        assert len(results) == 1
        # Endpoint contract only: what a summarize leaves behind is asserted by
        # TestLLMActionsWithMockLLM. Summarize may fail with LLM_NOT_AVAILABLE if no LLM is configured.
        if not results[0]["success"]:
            assert results[0].get("error") == "LLM_NOT_AVAILABLE", (
                f"Unexpected summarize error: {results[0]}"
            )

    def test_bulk_action_invalid_action(
        self, api_owned_file_uuid: str, api_token: str, backend_url: str
    ) -> None:
        """Bulk action with unknown action should return an error per file."""
        file_uuid = api_owned_file_uuid
        resp = requests.post(
            f"{backend_url}/api/files/management/bulk-action",
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            json={"file_uuids": [file_uuid], "action": "nonexistent_action"},
            timeout=30,
        )
        assert resp.status_code == 200
        results: list[dict[str, Any]] = resp.json()
        assert len(results) == 1
        assert results[0]["success"] is False

    def test_subtitle_export_formats(
        self, api_owned_file_uuid: str, api_token: str, backend_url: str
    ) -> None:
        """All three subtitle formats should return valid content."""
        file_uuid = api_owned_file_uuid
        for fmt, marker in [("srt", "-->"), ("webvtt", "WEBVTT"), ("txt", "")]:
            resp = requests.get(
                f"{backend_url}/api/files/{file_uuid}/subtitles",
                headers={"Authorization": f"Bearer {api_token}"},
                params={"subtitle_format": fmt},
                timeout=30,
            )
            assert resp.status_code == 200, f"{fmt} export failed: {resp.status_code}"
            if marker:
                assert marker in resp.text, f"{fmt} content missing expected marker '{marker}'"
            assert len(resp.text) > 20, f"{fmt} content too short"


# ---------------------------------------------------------------------------
# Helpers for end-to-end processing tests
# ---------------------------------------------------------------------------
def _wait_for_status_change(
    backend_url: str, token: str, file_uuid: str, *, away_from: str, timeout_secs: int = 60
) -> str:
    """Poll until *file_uuid*'s status differs from *away_from*.

    Args:
        backend_url: Base URL of the API under test.
        token: Bearer token.
        file_uuid: File to poll.
        away_from: The status the file is expected to leave.
        timeout_secs: Upper bound; the last observed status is returned on expiry so
            the caller's assertion reports what was actually seen.

    Returns:
        The first status observed that is not *away_from*, else the last one seen.
    """
    deadline = time.time() + timeout_secs
    status = away_from
    while time.time() < deadline:
        status = _get_file_status(backend_url, token, file_uuid)
        if status != away_from:
            return status
        # Pure API polling: no Playwright page here, so there is no locator to wait
        # on and the sleep IS the poll interval.
        time.sleep(1)
    return status


@pytest.fixture
def owned_media_file(owned_media_factory: Any, api_token: str) -> dict[str, Any]:
    """A completed media file this suite OWNS, deleted however the test ends.

    These tests used to pick "the shortest completed file" out of the dev library and
    run a **real reprocess** on it — re-running ASR and diarization over somebody's
    actual recording. That is the data-hygiene violation in issue #541, and it did
    real damage: it rewrote media_file 177598's transcript, created new speaker rows,
    and (through the auto-accept path in ``speaker_matching_service``) mutated the
    ambient "Joe Rogan" speaker profile's centroid and counters. The speakers page
    changed permanently and two visual baselines broke.

    Owning the file removes every part of that, and is also *faster*: a fixed 10 s clip
    against "the shortest ambient file under 300 s", which is why the old timeout was
    300 s in the first place.

    The upload/poll/delete machinery lives in ``e2e/conftest.py`` beside the other
    shared media fixtures, so the gender suite uses the same one implementation.
    """
    return dict(owned_media_factory(api_token))


def _get_file_status(backend_url: str, token: str, file_uuid: str) -> str:
    """Get the current status of a file."""
    resp = requests.get(
        f"{backend_url}/api/files/{file_uuid}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    assert resp.status_code == 200, f"Get file failed: {resp.status_code}"
    return str(resp.json().get("status", "unknown"))


# ---------------------------------------------------------------------------
# End-to-End Processing Tests (reprocess, summarize, retry)
# ---------------------------------------------------------------------------
class TestEndToEndProcessing:
    """Reprocess, summarize and speaker-ID, driven against a file this class OWNS.

    Every test here mutates the file it acts on — reprocess re-runs ASR and
    diarization, summarize writes ``summary_data``, speaker-ID writes suggestions.
    They used to do that to whatever ambient recording ``_get_shortest_completed_file``
    happened to return, which is issue #541. The ``owned_media_file`` fixture uploads a
    10 s clip and deletes it in a ``finally``, so nothing in the dev library is touched.
    """

    def test_reprocess_full_cycle(
        self, owned_media_file: dict[str, Any], api_token: str, backend_url: str
    ) -> None:
        """Trigger → transition → completion → transcript, as one causal chain.

        These were three separate tests that communicated through implicit
        cross-test DB state and source collection order, and the third carried a
        defensive "if not completed, reprocess again" branch that masked which
        assertion had actually failed. One test, three labelled phases.
        """
        file_uuid = owned_media_file["uuid"]
        assert owned_media_file["status"] == "completed"

        # Phase 1 — the reprocess is accepted.
        resp = requests.post(
            f"{backend_url}/api/files/management/bulk-action",
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            json={"file_uuids": [file_uuid], "action": "reprocess"},
            timeout=30,
        )
        assert resp.status_code == 200, f"Reprocess rejected: {resp.status_code} {resp.text[:300]}"
        results: list[dict[str, Any]] = resp.json()
        assert results[0]["success"] is True, f"Reprocess failed: {results[0]}"

        # Phase 2 — the file actually leaves `completed`.
        # Polled, not slept: a fixed wait is simultaneously too long when the
        # transition is instant and too short when the queue is busy, and it asserts
        # on whatever the clock happened to catch. This takes no page fixture, so the
        # API status IS the observable signal (issue #431).
        new_status = _wait_for_status_change(
            backend_url, api_token, file_uuid, away_from="completed"
        )
        assert new_status in ("pending", "processing", "queued"), (
            f"After reprocess, expected pending/processing/queued, got: {new_status}"
        )

        # Phase 3 — and comes back.
        final_status = wait_for_stable_completion(
            backend_url, api_token, file_uuid, timeout_secs=300
        )
        assert final_status == "completed", (
            f"File did not complete reprocessing: status={final_status}"
        )

        # Phase 4 — with a transcript. Real speech in the fixture is what keeps this
        # assertion meaningful; a synthetic tone would make it a test of ASR noise.
        resp = requests.get(
            f"{backend_url}/api/files/{file_uuid}/subtitles",
            headers={"Authorization": f"Bearer {api_token}"},
            params={"subtitle_format": "srt"},
            timeout=30,
        )
        assert resp.status_code == 200, f"SRT export failed after reprocess: {resp.status_code}"
        assert "-->" in resp.text, "Transcript should have timestamps after reprocess"
        assert len(resp.text) > 50, "Transcript should not be empty after reprocess"

    def test_summarize_api_returns_result(
        self, owned_media_file: dict[str, Any], api_token: str, backend_url: str
    ) -> None:
        """Summarize via API should either succeed or report LLM not configured."""
        file_uuid = owned_media_file["uuid"]
        status = wait_for_stable_completion(backend_url, api_token, file_uuid)
        assert status == "completed", f"File not completed for summarize: {status}"

        resp = requests.post(
            f"{backend_url}/api/files/management/bulk-action",
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            json={"file_uuids": [file_uuid], "action": "summarize"},
            timeout=30,
        )
        assert resp.status_code == 200
        results: list[dict[str, Any]] = resp.json()
        assert len(results) == 1
        # Either it succeeds (LLM configured) or returns LLM_NOT_AVAILABLE
        if results[0]["success"]:
            assert "message" in results[0]
        else:
            assert results[0].get("error") in ("LLM_NOT_AVAILABLE",), (
                f"Unexpected error: {results[0]}"
            )

    def test_retry_action_on_an_owned_file(
        self, owned_media_file: dict[str, Any], api_token: str, backend_url: str
    ) -> None:
        """The retry verb is accepted and reports a per-file result.

        This used to hunt the dev library for a file in ``error`` and retry **that**,
        which re-queued a real user's failed job — and, because it skipped when no such
        file existed, its correctness depended on what happened to be broken that day.
        Retrying a completed file is a legitimate request with a defined answer, so the
        endpoint contract is asserted without needing anything to be broken first.
        """
        resp = requests.post(
            f"{backend_url}/api/files/management/bulk-action",
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            json={"file_uuids": [owned_media_file["uuid"]], "action": "retry"},
            timeout=30,
        )
        assert resp.status_code == 200, f"Retry rejected: {resp.status_code} {resp.text[:300]}"
        results: list[dict[str, Any]] = resp.json()
        assert len(results) == 1
        assert "success" in results[0], f"Retry result has no verdict: {results[0]}"
        if not results[0]["success"]:
            assert results[0].get("error"), "an unsuccessful retry must say why"

    def test_speaker_id_api(
        self, owned_media_file: dict[str, Any], api_token: str, backend_url: str
    ) -> None:
        """Speaker identification via API should start a task or report LLM not available."""
        file_uuid = owned_media_file["uuid"]
        status = wait_for_stable_completion(backend_url, api_token, file_uuid)
        assert status == "completed", f"File not completed for speaker ID: {status}"

        resp = requests.post(
            f"{backend_url}/api/files/{file_uuid}/identify-speakers",
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=30,
        )
        # Either succeeds (LLM configured) or returns 503 (LLM not available)
        if resp.status_code == 200:
            data: dict[str, Any] = resp.json()
            assert "task_id" in data, f"Expected task_id in response: {data}"
            assert "message" in data
        elif resp.status_code == 503:
            # LLM not configured - this is acceptable
            data = resp.json()
            assert "detail" in data
        else:
            pytest.fail(
                f"Speaker ID returned unexpected status {resp.status_code}: {resp.text[:300]}"
            )


# ---------------------------------------------------------------------------
# The actions that call a model, against the mock LLM
# ---------------------------------------------------------------------------
# The summarize and speaker-ID tests above accept "LLM_NOT_AVAILABLE" or a 503, so they pass
# whether or not the feature produces anything. These activate a canned model (the
# `--with-mock-llm` overlay, which `run-dev-tests.sh` starts for the e2e phase) BEFORE the file
# is uploaded and assert the action's OUTPUT. They skip, with the fixture's reason, when the
# overlay is not running. The mock's replies are constants: this proves the action is wired from
# the endpoint through the Celery task to the stored row, and says nothing about quality.
MOCK_SUMMARY_MODEL = "mock-summary-json"
MOCK_SPEAKERS_MODEL = "mock-speakers-json"
MOCK_SPEAKER_NAMES = {"Alex Morgan", "Priya Natarajan"}
MOCK_RESULT_TIMEOUT_S = 180


def _active_mock_llm(register_mock_llm_provider: Any, api_token: str, backend_url: str, model: str):
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {api_token}"
    return register_mock_llm_provider(
        session, f"{backend_url}/api", model=model, name=f"Gallery action {model}"
    )


@pytest.fixture
def mock_summary_llm(register_mock_llm_provider: Any, api_token: str, backend_url: str):
    """The mock summary model, active for the test.

    Request it BEFORE ``owned_media_file``: the upload's own automatic summary then uses the
    mock too, so the summary that lands cannot have come from whatever was active before.
    """
    return _active_mock_llm(register_mock_llm_provider, api_token, backend_url, MOCK_SUMMARY_MODEL)


@pytest.fixture
def mock_speakers_llm(register_mock_llm_provider: Any, api_token: str, backend_url: str):
    """The mock speaker-ID model, active for the test (request before ``owned_media_file``)."""
    return _active_mock_llm(register_mock_llm_provider, api_token, backend_url, MOCK_SPEAKERS_MODEL)


def _mock_llm_models_seen() -> list[str]:
    """Models the mock container has been asked for, oldest first."""
    resp = requests.get(f"http://127.0.0.1:{MOCK_LLM_HOST_PORT}/_mock/requests", timeout=10)
    resp.raise_for_status()
    return [str(call["model"]) for call in resp.json()["requests"]]


class TestLLMActionsWithMockLLM:
    """Summarize and identify-speakers must leave their output behind, not merely be accepted."""

    def test_bulk_summarize_with_mock_llm_stores_a_summary(
        self,
        mock_summary_llm: dict[str, Any],
        owned_media_file: dict[str, Any],
        api_token: str,
        backend_url: str,
    ) -> None:
        file_uuid = owned_media_file["uuid"]
        resp = requests.post(
            f"{backend_url}/api/files/management/bulk-action",
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            json={"file_uuids": [file_uuid], "action": "summarize"},
            timeout=30,
        )
        assert resp.status_code == 200, (
            f"Bulk summarize failed: {resp.status_code} {resp.text[:300]}"
        )
        (result,) = resp.json()
        assert result["success"] is True, f"summarize refused with the mock active: {result}"
        assert "message" in result

        data = self._wait_for_mock_summary(backend_url, api_token, file_uuid)

        assert data.get("bluf"), f"stored summary has no BLUF: {sorted(data)}"
        assert data.get("brief_summary"), f"stored summary has no brief_summary: {sorted(data)}"
        assert isinstance(data.get("major_topics"), list) and data["major_topics"]
        assert data.get("mock_system_sha256"), "the reply did not come from the mock's scenario"
        assert data["metadata"]["provider"] == "custom"
        assert MOCK_SUMMARY_MODEL in _mock_llm_models_seen(), "the mock was never asked"

    def test_identify_speakers_with_mock_llm_stores_unapplied_suggestions(
        self,
        mock_speakers_llm: dict[str, Any],
        owned_media_file: dict[str, Any],
        api_token: str,
        backend_url: str,
    ) -> None:
        """An LLM suggestion is surfaced for a person to verify; it never renames the speaker."""
        file_uuid = owned_media_file["uuid"]
        resp = requests.post(
            f"{backend_url}/api/files/{file_uuid}/identify-speakers",
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=30,
        )
        assert resp.status_code == 200, (
            f"identify-speakers refused with the mock active: {resp.status_code} {resp.text[:300]}"
        )
        assert "task_id" in resp.json()

        suggested = self._wait_for_llm_suggestions(backend_url, api_token, file_uuid)

        for speaker in suggested:
            assert speaker["suggested_name"] in MOCK_SPEAKER_NAMES, speaker
            assert not speaker.get("display_name"), f"suggestion applied as the name: {speaker}"
            assert re.fullmatch(r"SPEAKER_\d+", str(speaker["name"])), speaker
        assert MOCK_SPEAKERS_MODEL in _mock_llm_models_seen(), "the mock was never asked"

    @staticmethod
    def _wait_for_mock_summary(backend_url: str, token: str, file_uuid: str) -> dict[str, Any]:
        """Poll the summary endpoint until the mock model's summary is stored; return it."""
        deadline = time.time() + MOCK_RESULT_TIMEOUT_S
        last = "no response"
        while time.time() < deadline:
            resp = requests.get(
                f"{backend_url}/api/files/{file_uuid}/summary",
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
            last = f"{resp.status_code} {resp.text[:200]}"
            if resp.status_code == 200:
                data: dict[str, Any] = resp.json()["summary_data"]
                if data.get("metadata", {}).get("model") == MOCK_SUMMARY_MODEL:
                    return data
            # Pure API polling: no Playwright page here, so the sleep IS the poll interval.
            time.sleep(2)
        pytest.fail(
            f"no summary from {MOCK_SUMMARY_MODEL} within {MOCK_RESULT_TIMEOUT_S}s ({last})"
        )

    @staticmethod
    def _wait_for_llm_suggestions(
        backend_url: str, token: str, file_uuid: str
    ) -> list[dict[str, Any]]:
        """Poll the file until at least one speaker carries an LLM suggestion; return those."""
        deadline = time.time() + MOCK_RESULT_TIMEOUT_S
        speakers: list[dict[str, Any]] = []
        while time.time() < deadline:
            resp = requests.get(
                f"{backend_url}/api/files/{file_uuid}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
            assert resp.status_code == 200, f"Get file failed: {resp.status_code}"
            speakers = resp.json().get("speakers", [])
            suggested = [s for s in speakers if s.get("suggestion_source") == "llm_analysis"]
            if suggested:
                return suggested
            time.sleep(2)  # API polling: no page, so the sleep IS the poll interval
        pytest.fail(f"no LLM suggestion stored within {MOCK_RESULT_TIMEOUT_S}s: {speakers}")


# ---------------------------------------------------------------------------
# UI File Selection & Interaction Tests
# ---------------------------------------------------------------------------
class TestFileSelectionUI:
    """Tests for individual file selection and interaction in the gallery."""

    @pytest.fixture(autouse=True)
    def setup(self, gallery_page: Page):
        """Store page reference."""
        self.page = gallery_page
        yield

    def test_clicking_file_card_navigates_to_details(self) -> None:
        """Clicking a file card in normal mode should navigate to file details."""
        first_card = self.page.locator(".file-card").first
        expect(first_card).to_be_visible(timeout=5000)
        first_card.click()
        # Should navigate to file details page
        self.page.wait_for_url("**/files/**", timeout=10000)
        assert "/files/" in self.page.url

    def test_individual_file_selection_via_ctrl_click(self) -> None:
        """Ctrl+clicking file cards should toggle individual selection."""
        first_card = self.page.locator(".file-card").first
        expect(first_card).to_be_visible(timeout=5000)

        # Ctrl+click to select (enters selection mode)
        first_card.click(modifiers=["Control"])

        # Should enter selection mode and show the selection toolbar; expect() polls, so a
        # fixed wait here would be pure waste (issue #431).
        expect(self.page.locator(".select-all-btn")).to_be_visible(timeout=5000)

        # File should be marked as selected
        selected = self.page.locator(".file-card.selected")
        assert selected.count() >= 1, "At least one file should be selected"

    def test_shift_click_range_selection(self, owned_media_factory: Any, api_token: str) -> None:
        """Shift+click should select a range of files.

        Needs >=3 cards. Rather than assert on however many ambient files the dev
        library happens to hold (0 on an empty/`--fresh` instance, and racy even on a
        populated one — `.count()` is a synchronous snapshot with no auto-wait, unlike
        `expect().to_be_visible()`), top up with this test's own uploads so the
        precondition is guaranteed rather than hoped for, then wait for at least 3
        cards to actually render before counting.
        """
        cards = self.page.locator(".file-card")
        # `.count()` is a synchronous snapshot with no auto-wait (unlike
        # `expect().to_be_visible()`), so it can race the grid's async fetch and read 0
        # even when the library is non-empty — poll briefly rather than trust one read.
        existing = 0
        for _ in range(10):
            existing = cards.count()
            if existing >= 3:
                break
            self.page.wait_for_timeout(300)
        if existing < 3:
            # Genuinely short on files (including a totally empty/`--fresh` instance) —
            # top up with owned uploads instead of asserting on however many ambient
            # files the dev library happens to hold.
            for _ in range(3 - existing):
                owned_media_factory(api_token)
            self.page.reload()
            self.page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)
            self.page.wait_for_selector(".file-card", timeout=15000)
        assert cards.count() >= 3, "Need at least 3 files for range selection test"

        # Ctrl+click first card to start selection
        cards.first.click(modifiers=["Control"])
        # Kept (issue #431): the shift+click below must land AFTER the anchor selection has
        # registered, or the range is computed from the wrong start card — an ordering
        # constraint no locator assertion expresses.
        self.page.wait_for_timeout(300)

        # Shift+click third card to select range
        cards.nth(2).click(modifiers=["Shift"])
        # Kept (issue #431): `selected.count()` below is a snapshot — no auto-wait.
        self.page.wait_for_timeout(300)

        # Should have at least 3 files selected
        selected = self.page.locator(".file-card.selected")
        assert selected.count() >= 3, (
            f"Range selection should select at least 3 files, got {selected.count()}"
        )

    def test_collections_button_opens_panel(self) -> None:
        """Collections button should open the collections panel/sidebar."""
        self.page.click(".collections-btn")
        # expect() below already polls, so a fixed wait here is pure waste (issue #431).
        # Collections panel should appear (varies by implementation)
        panel = self.page.locator(
            ".collections-panel, .collections-sidebar, [role=dialog], .modal-backdrop"
        )
        expect(panel.first).to_be_visible(timeout=5000)
