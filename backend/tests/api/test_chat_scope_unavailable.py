"""A conversation whose whole scope was destroyed says so before the user types (issue #1213).

Real Postgres. ``scope_unavailable`` on the conversation detail is what the UI's banner reads;
the send route refuses the next turn with 409 ``chat_scope_unavailable`` through the same rule
(``context_resolver.scope_is_unavailable``, unit-pinned in
``unit/chat/test_chat_scope_unavailable_rule.py``). Before #1213 the detail had no such field and a
turn into a dead scope answered 200 with an empty answer.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.schemas.chat import ChatScope
from app.services.access.request_context import RequestContext
from app.services.chat.context_resolver import scope_is_unavailable

pytestmark = pytest.mark.xdist_group("chat_scope_unavailable")


def _file(db_session, owner, **extra) -> MediaFile:
    file_uuid = uuid_pkg.uuid4()
    media_file = MediaFile(
        uuid=file_uuid,
        user_id=owner.id,
        filename="scope-unavailable.wav",
        storage_path=f"scope-unavailable/{file_uuid.hex}.wav",
        file_size=1,
        content_type="audio/wav",
        **extra,
    )
    db_session.add(media_file)
    db_session.commit()
    return media_file


def _create(client, headers, scope: dict) -> dict:
    response = client.post("/api/chat/conversations", headers=headers, json={"scope": scope})
    assert response.status_code == status.HTTP_201_CREATED, response.text
    body: dict = response.json()
    return body


def test_a_scope_of_only_destroyed_recordings_is_flagged(client, user_token_headers):
    created = _create(client, user_token_headers, {"file_uuids": [str(uuid_pkg.uuid4())]})

    detail = client.get(f"/api/chat/conversations/{created['uuid']}", headers=user_token_headers)

    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert detail.json()["scope_unavailable"] is True


def test_a_not_yet_completed_recording_keeps_the_scope(
    client, user_token_headers, normal_user, db_session
):
    pending = _file(db_session, normal_user, status="pending")
    created = _create(client, user_token_headers, {"file_uuids": [str(pending.uuid)]})

    assert created["scope_unavailable"] is False


def test_a_destroyed_recording_beside_a_collection_keeps_the_scope(client, user_token_headers):
    scope = {"file_uuids": [str(uuid_pkg.uuid4())], "collection_uuids": [str(uuid_pkg.uuid4())]}

    assert _create(client, user_token_headers, scope)["scope_unavailable"] is False


def test_an_empty_scope_is_never_unavailable(client, user_token_headers):
    assert _create(client, user_token_headers, {})["scope_unavailable"] is False


def test_someone_elses_recording_reads_exactly_like_a_destroyed_one(
    db_session, normal_user, other_user
):
    """A row the caller has no relation to must not answer differently from no row: otherwise
    the flag confirms that any guessed uuid exists (GH #514). The owner's answer is the control
    that the row really is there."""
    theirs = _file(db_session, other_user, status="completed")
    scope = ChatScope(file_uuids=[str(theirs.uuid)])
    nobodys = ChatScope(file_uuids=[str(uuid_pkg.uuid4())])
    stranger = RequestContext(user=normal_user)

    assert scope_is_unavailable(db_session, stranger, scope) is True
    assert scope_is_unavailable(db_session, stranger, nobodys) is True
    assert scope_is_unavailable(db_session, RequestContext(user=other_user), scope) is False


def test_the_detail_counts_only_the_picked_recordings_still_reachable(
    client, user_token_headers, normal_user, other_user, db_session
):
    """The context bar's source count (#1213): a deleted pick, or one the caller cannot reach,
    no longer counts. Before this the bar read ``scope.file_uuids.length`` and still said
    "2 sources" with one of them gone."""
    mine = _file(db_session, normal_user, status="completed")
    theirs = _file(db_session, other_user, status="completed")
    scope = {"file_uuids": [str(mine.uuid), str(uuid_pkg.uuid4()), str(theirs.uuid)]}

    created = _create(client, user_token_headers, scope)
    detail = client.get(f"/api/chat/conversations/{created['uuid']}", headers=user_token_headers)

    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert len(detail.json()["scope"]["file_uuids"]) == 3
    assert detail.json()["scope_files_available"] == 1
    assert detail.json()["scope_unavailable"] is False


def test_a_scope_with_no_picks_reports_no_available_count(client, user_token_headers):
    assert _create(client, user_token_headers, {})["scope_files_available"] == 0
