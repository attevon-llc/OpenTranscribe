"""Golden path (R18): one real file through the shipped product, end to end.

Sign in, upload ``sample_short.wav`` (real speech), reach the completed state with
segments and a speaker, search for a word of the transcript, download an export, load an
admin page, sign out. No opt-in variable and no language model: the engine runs for real
and nothing else is needed. Run on a throwaway stack only:

    scripts/test/e2e/run-e2e.sh --fresh <name> -m golden_path

The upload is a real speech clip on purpose. The suite's generated ``sample_audio`` sine
tone has no speech, so the file ends in ``status == "error"`` and the completed-state step
fails: that is the red proof for this test. The file is deleted when the module ends.
"""

from __future__ import annotations

import time
import uuid

import pytest
import requests
from pipeline_upload import distinctive_word
from pipeline_upload import transcribed_upload
from playwright.sync_api import Page
from playwright.sync_api import expect

pytestmark = [pytest.mark.golden_path, pytest.mark.e2e]

SEARCH_WAIT_S = 90


@pytest.fixture(scope="module")
def golden_file(api_session: requests.Session, backend_url: str, admin_token: str):
    """Upload once; every step below reads the same finished file."""
    with transcribed_upload(
        api_session,
        backend_url,
        admin_token,
        title="golden-path",
        filename=f"golden-path-{uuid.uuid4().hex[:8]}.wav",
    ) as uploaded:
        yield uploaded


def test_upload_completes_with_segments_and_a_speaker(
    golden_file, api_session: requests.Session, backend_url: str
):
    file_uuid, segments = golden_file
    assert all(s.get("text", "").strip() for s in segments), "a segment has empty text"

    detail = api_session.get(f"{backend_url}/api/files/{file_uuid}", timeout=30)
    assert detail.ok, f"{detail.status_code} {detail.text[:300]}"
    body = detail.json()
    assert body["status"] == "completed"
    assert body.get("speakers"), "completed file has no speaker: diarization produced nothing"


def test_search_finds_a_word_of_the_transcript(
    golden_file, api_session: requests.Session, backend_url: str
):
    file_uuid, segments = golden_file
    word = distinctive_word(segments)
    body: dict = {}
    deadline = time.time() + SEARCH_WAIT_S
    while time.time() < deadline:
        resp = api_session.get(
            f"{backend_url}/api/search",
            params={"q": word, "file_uuid": file_uuid},
            timeout=20,
        )
        assert resp.ok, f"search failed: {resp.status_code} {resp.text[:300]}"
        body = resp.json()
        if body.get("total_results", 0) > 0:
            break
        time.sleep(3)
    hits = [hit.get("file_uuid") for hit in body.get("results", [])]
    assert file_uuid in hits, f"search for {word!r} never returned {file_uuid} (hits: {hits})"


def test_export_downloads_with_content(
    golden_file, api_session: requests.Session, backend_url: str
):
    file_uuid, segments = golden_file
    resp = api_session.get(
        f"{backend_url}/api/files/{file_uuid}/export", params={"format": "txt"}, timeout=60
    )
    assert resp.status_code == 200, f"{resp.status_code} {resp.text[:300]}"
    assert resp.content.strip(), "the export is empty"
    assert distinctive_word(segments).lower() in resp.text.lower(), (
        "the export does not contain the transcript"
    )


def test_sign_in_admin_page_and_sign_out(authenticated_page: Page, base_url: str):
    """Sign in happens in the fixture; then an admin-only call answers, then sign out."""
    page = authenticated_page
    users = page.request.get(f"{base_url}/api/admin/users")
    assert users.status == 200, f"admin users list: {users.status} {users.text()[:200]}"

    page.locator(".user-button").first.click()
    page.locator(
        "button:has-text('Logout'), button:has-text('Sign Out'), "
        "a:has-text('Logout'), .logout-btn, [data-action=logout]"
    ).first.click()
    page.wait_for_url("**/login**", timeout=10_000)
    expect(page.locator("#email")).to_be_visible()
