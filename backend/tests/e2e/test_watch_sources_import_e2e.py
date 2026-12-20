"""E2E: a credentialed S3 watch source really imports files (issue #26).

Seeds a throwaway bucket on the stack's own object store (``watch_seed.py``), adds an S3 watch
source for it through the Settings UI with an access key and secret, scans, and asserts the real
pipeline result: both files listed in the history modal, both COMPLETED with segments, a second
scan imports nothing, the secret is never returned by the API, and the imported files are gone
after cleanup.

Unlike ``test_watch_sources_e2e.py`` nothing here is skipped: an unreachable object store, a
rejected endpoint or a failed scan is a failure of this test, not an environment skip. It needs
no watch overlay (an S3 source is not the host-folder mount), only the stack's object store and
workers; the runner exports ``MINIO_ROOT_PASSWORD`` (see ``watch_seed.py``).

Run: ``scripts/test/e2e/run-e2e.sh`` (phase ``watch``) or
``pytest backend/tests/e2e/test_watch_sources_import_e2e.py -v``.
"""

from __future__ import annotations

import time
import uuid

import pytest
import requests
from conftest import wait_for_stable_completion
from form_login import authenticated_app_page
from form_login import logged_in_storage_state
from playwright.sync_api import Page
from playwright.sync_api import expect
from watch_seed import SEED_FILES
from watch_seed import _delete_library_file
from watch_seed import remove_imports
from watch_seed import s3_credentials
from watch_seed import s3_endpoint_for_stack
from watch_seed import throwaway_bucket

pytestmark = [pytest.mark.watch]

IMPORT_TIMEOUT_S = 600
SCAN_TIMEOUT_S = 180
SOURCE_PREFIX = "e2e-watch-"


@pytest.fixture(scope="module")
def auth_storage_state(browser, base_url: str):
    yield from logged_in_storage_state(browser, base_url)


@pytest.fixture
def app_page(browser, auth_storage_state: str, base_url: str):
    yield from authenticated_app_page(browser, auth_storage_state, base_url)


@pytest.fixture
def seeded_bucket(backend_url: str):
    """A seeded throwaway bucket; the bucket and everything imported from it go on teardown."""
    with throwaway_bucket(backend_url) as bucket:
        yield bucket


def _open_watch_sources(page: Page) -> None:
    page.locator(".user-button").click()
    settings_item = page.locator(".dropdown-menu .dropdown-item", has_text="Settings")
    expect(settings_item.first).to_be_visible(timeout=5000)
    settings_item.first.click()
    expect(page.locator(".settings-modal")).to_be_visible(timeout=10000)
    nav = page.locator(".settings-sidebar .nav-item", has_text="Watch Sources")
    expect(nav.first).to_be_visible(timeout=8000)
    nav.first.click()


def _find_source(backend_url: str, headers: dict[str, str], name: str) -> dict:
    resp = requests.get(f"{backend_url}/api/watch-sources", headers=headers, timeout=30)
    assert resp.status_code == 200, resp.text
    matches = [s for s in resp.json()["sources"] if s["name"] == name]
    assert len(matches) == 1, f"expected one source named {name}, found {len(matches)}"
    source: dict = matches[0]
    return source


def _files(backend_url: str, headers: dict[str, str], source_uuid: str) -> list[dict]:
    resp = requests.get(
        f"{backend_url}/api/watch-sources/{source_uuid}/files",
        headers=headers,
        params={"limit": 200},
        timeout=30,
    )
    assert resp.status_code == 200, resp.text
    files: list[dict] = resp.json()["files"]
    return files


def _scan_and_wait(backend_url: str, headers: dict[str, str], source_uuid: str) -> dict:
    """Trigger one scan and wait until the source reports a newer ``last_scan_at``."""
    before = requests.get(
        f"{backend_url}/api/watch-sources/{source_uuid}", headers=headers, timeout=30
    ).json()
    resp = requests.post(
        f"{backend_url}/api/watch-sources/{source_uuid}/scan", headers=headers, timeout=30
    )
    assert resp.status_code == 200, f"scan was not accepted: {resp.status_code} {resp.text}"
    deadline = time.time() + SCAN_TIMEOUT_S
    after = before
    while time.time() < deadline:
        after = requests.get(
            f"{backend_url}/api/watch-sources/{source_uuid}", headers=headers, timeout=30
        ).json()
        if after.get("last_scan_at") and after.get("last_scan_at") != before.get("last_scan_at"):
            break
        time.sleep(3)
    else:
        pytest.fail(f"scan did not finish within {SCAN_TIMEOUT_S}s: {after}")
    assert after.get("last_scan_status") != "error", (
        f"scan reported an error: {after.get('last_scan_message')}"
    )
    result: dict = after
    return result


def _add_s3_source_through_ui(page: Page, name: str, bucket: str) -> None:
    access_key, secret_key = s3_credentials()
    _open_watch_sources(page)
    page.get_by_role("button", name="Add Watch Source").click()
    dialog = page.locator(".modal-container")
    page.fill("#ws-name", name)
    page.select_option("#ws-type", "s3")
    page.fill("#ws-s3ep", s3_endpoint_for_stack())
    page.fill("#ws-s3b", bucket)
    page.fill("#ws-s3r", "us-east-1")
    page.fill("#ws-s3ak", access_key)
    page.fill("#ws-s3sk", secret_key)
    page.get_by_label("Use SSL/TLS").uncheck()
    for _ in range(3):
        nxt = dialog.get_by_role("button", name="Next", exact=True)
        expect(nxt).to_be_enabled(timeout=5000)
        nxt.click()
        # Every step renders its own enabled "Next"; see test_watch_sources_e2e.py (issue #431).
        page.wait_for_timeout(200)
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator(".source-card", has_text=name).first).to_be_visible(timeout=10000)


def test_s3_source_imports_files_once(
    app_page: Page, backend_url: str, admin_token: str, seeded_bucket: str
) -> None:
    headers = {"Authorization": f"Bearer {admin_token}"}
    name = f"{SOURCE_PREFIX}import-{uuid.uuid4().hex[:8]}"
    secret = s3_credentials()[1]

    _add_s3_source_through_ui(app_page, name, seeded_bucket)
    try:
        source = _find_source(backend_url, headers, name)
        source_uuid = source["uuid"]

        # The secret is write-only: the API says one is stored and never returns it.
        raw = requests.get(
            f"{backend_url}/api/watch-sources/{source_uuid}", headers=headers, timeout=30
        )
        assert raw.status_code == 200, raw.text
        assert raw.json()["has_s3_secret_key"] is True
        assert secret not in raw.text, "the object-store secret was returned by the API"
        assert (
            secret
            not in requests.get(
                f"{backend_url}/api/watch-sources", headers=headers, timeout=30
            ).text
        ), "the object-store secret was returned by the list endpoint"

        _scan_and_wait(backend_url, headers, source_uuid)

        deadline = time.time() + IMPORT_TIMEOUT_S
        rows: list[dict] = []
        while time.time() < deadline:
            rows = _files(backend_url, headers, source_uuid)
            errored = [r for r in rows if r["status"] == "error"]
            assert not errored, f"an import failed: {errored}"
            if sum(1 for r in rows if r["status"] == "imported") == len(SEED_FILES):
                break
            time.sleep(5)
        imported = {r["filename"]: r for r in rows if r["status"] == "imported"}
        assert sorted(imported) == sorted(SEED_FILES), (
            f"expected both seeded files imported, got {[(r['filename'], r['status']) for r in rows]}"
        )

        # The history modal lists both files.
        _open_watch_sources(app_page)
        card = app_page.locator(".source-card", has_text=name).first
        card.get_by_role("button", name="Files").click()
        dialog = app_page.locator(".modal-container")
        for filename in SEED_FILES:
            expect(dialog.get_by_text(filename).first).to_be_visible(timeout=10000)
        dialog.get_by_role("button", name="Close", exact=True).click()

        # Both reach COMPLETED with segments.
        library_uuids = [r["media_file_uuid"] for r in imported.values()]
        for file_uuid in library_uuids:
            assert file_uuid, "an imported row carries no library file"
            status = wait_for_stable_completion(
                backend_url, admin_token, file_uuid, IMPORT_TIMEOUT_S
            )
            assert status == "completed", f"{file_uuid} ended in {status}"
            segments = requests.get(
                f"{backend_url}/api/files/{file_uuid}/segments",
                headers=headers,
                params={"segment_limit": 500},
                timeout=30,
            ).json()
            assert segments.get("transcript_segments"), f"{file_uuid} completed with no segments"

        # A second scan imports nothing: same tracked rows, same library files.
        _scan_and_wait(backend_url, headers, source_uuid)
        again = _files(backend_url, headers, source_uuid)
        assert len(again) == len(SEED_FILES), (
            f"a second scan changed the history: {[(r['filename'], r['status']) for r in again]}"
        )
        assert sorted(r["media_file_uuid"] for r in again if r["media_file_uuid"]) == sorted(
            library_uuids
        ), "a second scan imported a duplicate"

        # Deleting the source keeps the imported media by design; removing the imports
        # (what a user does next) leaves nothing behind.
        deleted = requests.delete(
            f"{backend_url}/api/watch-sources/{source_uuid}", headers=headers, timeout=30
        )
        assert deleted.status_code == 200, deleted.text
        assert (
            requests.get(
                f"{backend_url}/api/watch-sources/{source_uuid}", headers=headers, timeout=30
            ).status_code
            == 404
        )
        for file_uuid in library_uuids:
            _delete_library_file(backend_url, headers, file_uuid)
        gone_deadline = time.time() + 120
        for file_uuid in library_uuids:
            code = 200
            while time.time() < gone_deadline:
                code = requests.get(
                    f"{backend_url}/api/files/{file_uuid}", headers=headers, timeout=30
                ).status_code
                if code == 404:
                    break
                time.sleep(3)
            assert code == 404, f"imported file {file_uuid} still exists (HTTP {code})"
    finally:
        remove_imports(backend_url, seeded_bucket)
