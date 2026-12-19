"""E2E: how a chat answer reads once a recording it drew on is gone (#1213).

Three states, each reached through the real backend path and read in the real page:

* an ordinary delete keeps the answer text and adds the "source deleted" mark;
* a takedown (quarantine) withdraws the answer at read time: placeholder, no text, no copy
  button. GDPR erasure reaches the same ``withdrawn`` rendering, but it is scheduled behind a
  grace period and removes the account the answer belongs to, so it cannot be driven from a
  browser test; its tier is covered at integration level;
* a conversation whose whole scope was destroyed shows the ``scope_unavailable`` banner, and
  both of its actions work.

Everything is a throwaway: the viewer is the session ``second_user`` (a non-admin, so a takedown
hides the answer from them the way it does for any reader), who owns a REAL uploaded clip (the
answer's source link only exists when retrieval found real chunks), a mock-LLM config and a
conversation. The mock LLM (``mock-echo``) returns the prompt it was sent, which carries the
question's unique marker, so "the text is still there" is a fact about this answer.

Requires ``./opentr.sh start dev --with-mock-llm``; skips without it.
"""

from __future__ import annotations

import time
import uuid as uuid_pkg
from collections.abc import Iterator

import pytest
import requests
from conftest import COMMITTED_SAMPLE_MEDIA
from conftest import OWNED_MEDIA_PREFIX
from conftest import delete_media_file
from conftest import unique_conversation_title
from conftest import wait_for_stable_completion
from owned_corpus import _wait_for_chunks_indexed
from playwright.sync_api import Page
from playwright.sync_api import expect
from timeouts import APP_SHELL_READY_MS

from tests.fixtures.mock_llm import mock_llm_serving

pytestmark = [pytest.mark.chat, pytest.mark.xdist_group("chat-ingest")]

MOCK_BACKEND_URL = "http://mock-llm:5199/v1"
STATE_POLL_TIMEOUT_S = 90.0
PAGE_TIMEOUT_MS = 30_000
TAKEDOWN_REASON = "e2e chat source-state takedown"


@pytest.fixture
def viewer_api(backend_url: str, second_user: dict[str, str]) -> requests.Session:
    """An API session logged in as the throwaway second user (the answer's owner and reader)."""
    session = requests.Session()
    response = session.post(
        f"{backend_url}/api/auth/token",
        data={"username": second_user["email"], "password": second_user["password"]},
        timeout=30,
    )
    assert response.status_code == 200, f"second user login failed: {response.status_code}"
    csrf = session.cookies.get("csrf_token")
    assert csrf, "login did not set a csrf_token cookie"
    session.headers["X-CSRF-Token"] = csrf
    session.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    return session


@pytest.fixture
def viewer_token(viewer_api: requests.Session) -> str:
    return str(viewer_api.headers["Authorization"]).removeprefix("Bearer ")


@pytest.fixture
def viewer_file(backend_url: str, viewer_token: str) -> Iterator[str]:
    """A real, transcribed and indexed upload owned by the viewer; removed however the test ends."""
    if not mock_llm_serving():
        pytest.skip("Requires the mock LLM: ./opentr.sh start dev --with-mock-llm")
    name = f"{OWNED_MEDIA_PREFIX}{uuid_pkg.uuid4().hex[:8]}{COMMITTED_SAMPLE_MEDIA.suffix}"
    with COMMITTED_SAMPLE_MEDIA.open("rb") as handle:
        response = requests.post(
            f"{backend_url}/api/files",
            headers={"Authorization": f"Bearer {viewer_token}"},
            files={"file": (name, handle, "audio/wav")},
            timeout=300,
        )
    assert response.status_code == 200, (
        f"upload failed: {response.status_code} {response.text[:300]}"
    )
    file_uuid = str(response.json()["uuid"])
    try:
        status = wait_for_stable_completion(backend_url, viewer_token, file_uuid, timeout_secs=600)
        assert status == "completed", f"the upload never completed (status={status})"
        _wait_for_chunks_indexed(file_uuid)
        yield file_uuid
    finally:
        delete_media_file(backend_url, viewer_token, file_uuid)


@pytest.fixture
def mock_config_uuid(viewer_api: requests.Session, backend_url: str) -> Iterator[str]:
    """A ``mock-echo`` provider config owned by the viewer."""
    created = viewer_api.post(
        f"{backend_url}/api/llm-settings",
        json={
            "name": unique_conversation_title("source-state-llm"),
            "provider": "custom",
            "model_name": "mock-echo",
            "base_url": MOCK_BACKEND_URL,
            "api_key": "mock-key-not-secret",
        },
        timeout=30,
    )
    assert created.status_code == 200, created.text[:300]
    config_uuid = str(created.json()["uuid"])
    try:
        yield config_uuid
    finally:
        viewer_api.delete(f"{backend_url}/api/llm-settings/config/{config_uuid}", timeout=30)


@pytest.fixture
def answered_conversation(
    viewer_api: requests.Session,
    backend_url: str,
    viewer_file: str,
    mock_config_uuid: str,
) -> Iterator[dict[str, str]]:
    """A conversation scoped to ``viewer_file`` holding one finished, source-linked answer."""
    made = viewer_api.post(
        f"{backend_url}/api/chat/conversations",
        json={
            "title": unique_conversation_title("source-state"),
            "llm_config_uuid": mock_config_uuid,
            "scope": {
                "file_uuids": [viewer_file],
                "collection_uuids": [],
                "tag_names": [],
                "speakers": [],
            },
            "settings": {"use_context": True},
        },
        timeout=30,
    )
    assert made.status_code == 201, made.text[:300]
    conversation_uuid = str(made.json()["uuid"])
    try:
        marker = f"keptmarker{uuid_pkg.uuid4().hex[:10]}"
        # The reply streams; reading it to the end is what lets the server persist the answer
        # and its source links in one transaction.
        with viewer_api.post(
            f"{backend_url}/api/chat/conversations/{conversation_uuid}/messages",
            json={"content": f"What is discussed? {marker}"},
            stream=True,
            timeout=120,
        ) as stream:
            assert stream.status_code == 200, stream.text[:300]
            for _ in stream.iter_content(chunk_size=None):
                pass
        answer = _assistant_message(viewer_api, backend_url, conversation_uuid)
        assert answer["source_state"] is None, "a fresh answer must not carry a source mark"
        assert marker in answer["content"], "mock-echo did not echo the question marker"
        yield {"uuid": conversation_uuid, "marker": marker}
    finally:
        viewer_api.delete(f"{backend_url}/api/chat/conversations/{conversation_uuid}", timeout=15)


def _assistant_message(session: requests.Session, backend_url: str, conversation: str) -> dict:
    response = session.get(
        f"{backend_url}/api/chat/conversations/{conversation}/messages", timeout=30
    )
    assert response.status_code == 200, response.text[:300]
    assistants = [m for m in response.json()["messages"] if m["role"] == "assistant"]
    assert len(assistants) == 1, f"expected exactly one answer, found {len(assistants)}"
    return dict(assistants[0])


def _wait_for_source_state(
    session: requests.Session, backend_url: str, conversation: str, expected: str
) -> dict:
    """Poll the API until the answer carries ``expected``; the destroy runs on a worker."""
    deadline = time.monotonic() + STATE_POLL_TIMEOUT_S
    seen = None
    while time.monotonic() < deadline:
        message = _assistant_message(session, backend_url, conversation)
        seen = message["source_state"]
        if seen == expected:
            return message
        time.sleep(2.0)  # pure API poll: no page exists yet, so the sleep is the interval
    raise AssertionError(f"answer never reached source_state={expected!r}; last seen {seen!r}")


def _destroy_file(session: requests.Session, backend_url: str, file_uuid: str) -> None:
    """Delete then purge (a delete only trashes since #1101; the policy runs at the purge)."""
    deleted = session.delete(f"{backend_url}/api/files/{file_uuid}", timeout=30)
    assert deleted.status_code in (200, 204), deleted.text[:300]
    purged = session.delete(f"{backend_url}/api/files/{file_uuid}/purge", timeout=30)
    assert purged.status_code == 202, purged.text[:300]


def _open_conversation(page: Page, base_url: str, conversation: str) -> None:
    page.goto(f"{base_url}/chat/{conversation}")
    page.wait_for_selector('[data-testid="chat-composer-input"]', timeout=APP_SHELL_READY_MS)


def test_ordinary_delete_keeps_the_answer_and_marks_it(
    second_user_page: Page,
    base_url: str,
    backend_url: str,
    viewer_api: requests.Session,
    viewer_file: str,
    answered_conversation: dict[str, str],
) -> None:
    _destroy_file(viewer_api, backend_url, viewer_file)
    message = _wait_for_source_state(
        viewer_api, backend_url, answered_conversation["uuid"], "source_deleted"
    )
    assert answered_conversation["marker"] in message["content"], "an ordinary delete lost the text"

    _open_conversation(second_user_page, base_url, answered_conversation["uuid"])
    answer = second_user_page.locator('[data-testid="chat-message-assistant"]').first
    expect(answer.locator('[data-testid="chat-source-deleted"]')).to_be_visible(
        timeout=PAGE_TIMEOUT_MS
    )
    expect(answer).to_contain_text(answered_conversation["marker"])
    expect(answer.locator('[data-testid="chat-source-withdrawn"]')).to_have_count(0)
    expect(answer.get_by_role("button", name="Copy", exact=True)).to_be_visible()


def test_takedown_withdraws_the_answer_for_its_reader(
    second_user_page: Page,
    base_url: str,
    backend_url: str,
    api_session: requests.Session,
    viewer_api: requests.Session,
    viewer_file: str,
    answered_conversation: dict[str, str],
) -> None:
    quarantined = api_session.post(
        f"{backend_url}/api/admin/files/{viewer_file}/quarantine",
        json={
            "reason": TAKEDOWN_REASON,
            "legal_hold": False,
            "operator_action_reason": "e2e takedown with no recorded notice",
        },
        timeout=30,
    )
    assert quarantined.status_code == 200, quarantined.text[:300]
    try:
        withdrawn = _wait_for_source_state(
            viewer_api, backend_url, answered_conversation["uuid"], "withdrawn"
        )
        assert withdrawn["content"] == "", "a withdrawn answer must not carry its text"

        _open_conversation(second_user_page, base_url, answered_conversation["uuid"])
        answer = second_user_page.locator('[data-testid="chat-message-assistant"]').first
        expect(answer.locator('[data-testid="chat-source-withdrawn"]')).to_be_visible(
            timeout=PAGE_TIMEOUT_MS
        )
        expect(answer.locator('[data-testid="chat-source-deleted"]')).to_have_count(0)
        expect(answer.get_by_role("button", name="Copy", exact=True)).to_have_count(0)
        assert answered_conversation["marker"] not in answer.inner_text(), (
            "the withdrawn answer's text is still on the page"
        )
    finally:
        released = api_session.post(
            f"{backend_url}/api/admin/files/{viewer_file}/release", timeout=30
        )
        assert released.status_code == 200, f"takedown not lifted: {released.text[:300]}"


def test_scope_of_deleted_recordings_offers_both_ways_forward(
    second_user_page: Page,
    base_url: str,
    backend_url: str,
    viewer_api: requests.Session,
    viewer_file: str,
    answered_conversation: dict[str, str],
) -> None:
    conversation = answered_conversation["uuid"]
    _destroy_file(viewer_api, backend_url, viewer_file)
    _wait_for_source_state(viewer_api, backend_url, conversation, "source_deleted")

    page = second_user_page
    banner = page.locator('[data-testid="chat-scope-unavailable"]')
    _open_conversation(page, base_url, conversation)
    expect(banner).to_be_visible(timeout=PAGE_TIMEOUT_MS)

    # "Choose recordings" opens the picker; closing it leaves the banner, as nothing was chosen.
    page.locator('[data-testid="chat-scope-unavailable-choose"]').click()
    expect(page.locator('[data-testid="picker-confirm"]')).to_be_visible(timeout=PAGE_TIMEOUT_MS)
    page.keyboard.press("Escape")
    expect(page.locator('[data-testid="picker-confirm"]')).to_have_count(0)
    expect(banner).to_be_visible()

    # "Search all my recordings" is the deliberate widening: the scope empties and the banner goes.
    page.locator('[data-testid="chat-scope-unavailable-all"]').click()
    expect(banner).to_have_count(0, timeout=PAGE_TIMEOUT_MS)
    expect(page.locator('[data-testid="chat-scope-all"]')).to_be_visible()
    detail = viewer_api.get(f"{backend_url}/api/chat/conversations/{conversation}", timeout=30)
    assert detail.status_code == 200, detail.text[:300]
    assert detail.json()["scope"]["file_uuids"] == []
    assert detail.json()["scope_unavailable"] is False
