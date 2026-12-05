"""A conversation whose whole scope was destroyed says so before the user types (issue #1213).

Real Postgres. ``scope_unavailable`` on the conversation detail is what the UI's banner reads;
the send route refuses the next turn with 409 ``chat_scope_unavailable`` through the same rule
(``context_resolver.scope_is_unavailable``, unit-pinned in
``unit/test_chat_scope_unavailable_rule.py``). Before #1213 the detail had no such field and a
turn into a dead scope answered 200 with an empty answer.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.schemas.chat import ChatScope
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


def test_another_tenants_existing_recording_is_not_reported_destroyed(db_session, other_user):
    """Existence, not access: a row the caller cannot read still exists, so no 409."""
    theirs = _file(db_session, other_user, status="completed")

    assert scope_is_unavailable(db_session, ChatScope(file_uuids=[str(theirs.uuid)])) is False
