"""Chat answers after a recording they drew on is destroyed: the tiered policy (issue #1213).

Real Postgres, real routes; object storage, OpenSearch and the speaker-aggregate refresh are
stubbed at ``purge_media_file``'s seams (the same fixture as
``unit/files/test_purge_media_file_write_phase.py``). Each case would fail before #1213:

(a) an ordinary purge keeps the answer text and marks it ``source_deleted``;
(b) a GDPR erasure empties it (``withdrawn``) and the export shows the tombstone, not the text;
(c) a recording that was only OFFERED to the model (never cited) reaches the answer too;
(d) another user's conversation over the same shared recording is reached as well;
(e) a takedown hides the answer at read time and lifting it restores the text unchanged;
(f) a row deleted without the hook is recovered by the daily sweep;
(g) an erasure after an ordinary mark still withdraws (never the reverse).
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import Any
from typing import cast

import pytest
from fastapi import status

from app.models.chat import ROLE_ASSISTANT
from app.models.chat import ROLE_USER
from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.models.media import MediaFile
from app.services.chat import message_source_queries
from app.services.chat.derived_message_policy import reconcile_orphaned_sources
from app.services.files import file_cleanup_service as fcs
from app.services.privacy import gdpr_erasure_steps

ANSWER = "The board approved the budget [1]."
REASONING = "The excerpt says the budget passed."
QUESTION = "What did the board decide?"

pytestmark = pytest.mark.xdist_group("chat_deleted_source_policy")


@pytest.fixture
def quiet_stores(monkeypatch):
    monkeypatch.setattr(fcs, "_purge_external_copies", lambda plan: [])
    monkeypatch.setattr(fcs, "_refresh_surviving_centroids", lambda db, owner_id, plan: [])


def _file(db_session, owner, **extra: Any) -> MediaFile:
    file_uuid = uuid_pkg.uuid4()
    media_file = MediaFile(
        uuid=file_uuid,
        user_id=owner.id,
        filename=f"derived-{file_uuid.hex[:8]}.wav",
        storage_path=f"derived-source-test/{file_uuid.hex}.wav",
        file_size=1,
        content_type="audio/wav",
        status="completed",
        **extra,
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    return media_file


def _answer(db_session, owner, media_file: MediaFile, *, cited: bool) -> tuple[str, int]:
    """A conversation whose answer drew on ``media_file``; returns (conversation uuid, msg id)."""
    conversation = ChatConversation(uuid=uuid_pkg.uuid4(), user_id=owner.id, context={})
    db_session.add(conversation)
    db_session.flush()
    db_session.add(ChatMessage(conversation_id=conversation.id, role=ROLE_USER, content=QUESTION))
    file_uuid = str(media_file.uuid)
    citations = [{"id": 1, "file_uuid": file_uuid, "title": "t", "snippet": "s"}] if cited else None
    message = ChatMessage(
        conversation_id=conversation.id,
        role=ROLE_ASSISTANT,
        content=ANSWER,
        reasoning_content=REASONING,
        citations=citations,
    )
    db_session.add(message)
    db_session.flush()
    message_source_queries.insert_message_sources(db_session, int(message.id), [(file_uuid, cited)])
    db_session.commit()
    return str(conversation.uuid), int(message.id)


def _assistant(client, headers, conversation_uuid: str) -> dict:
    response = client.get(f"/api/chat/conversations/{conversation_uuid}/messages", headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    return next(m for m in response.json()["messages"] if m["role"] == ROLE_ASSISTANT)


def _row(db_session, message_id: int) -> ChatMessage:
    db_session.expire_all()
    return cast(ChatMessage, db_session.get(ChatMessage, message_id))


def test_a_ordinary_purge_keeps_the_text_and_marks_it(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    media_file = _file(db_session, normal_user)
    conversation_uuid, _ = _answer(db_session, normal_user, media_file, cited=True)

    result = fcs.purge_media_file(db_session, media_file)

    assert result["deleted"] is True, result
    assert result["chat_messages_marked"] == 1
    assistant = _assistant(client, user_token_headers, conversation_uuid)
    assert assistant["source_state"] == "source_deleted"
    assert assistant["content"] == ANSWER
    assert assistant["reasoning_content"] == REASONING


def test_b_gdpr_erasure_withdraws_the_text_and_the_export_shows_the_tombstone(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    media_file = _file(db_session, normal_user)
    conversation_uuid, message_id = _answer(db_session, normal_user, media_file, cited=True)
    summary: dict[str, Any] = {"legal_holds_skipped": 0, "errors": [], "media_files_deleted": 0}

    gdpr_erasure_steps._purge_files(db_session, [media_file], summary)

    assert summary["media_files_deleted"] == 1, summary
    assert summary["chat_messages_withdrawn"] == 1
    row = _row(db_session, message_id)
    assert (row.content, row.reasoning_content, row.source_state) == ("", None, "withdrawn")
    assistant = _assistant(client, user_token_headers, conversation_uuid)
    assert (assistant["content"], assistant["source_state"]) == ("", "withdrawn")

    exported = client.get(
        f"/api/chat/conversations/{conversation_uuid}/export",
        headers=user_token_headers,
        params={"format": "markdown"},
    )
    assert exported.status_code == status.HTTP_200_OK, exported.text
    assert "removed because a recording it used was erased" in exported.text
    assert "approved the budget" not in exported.text
    assert QUESTION in exported.text  # the user's own question stays


def test_c_an_offered_but_uncited_recording_reaches_the_answer(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    media_file = _file(db_session, normal_user)
    conversation_uuid, _ = _answer(db_session, normal_user, media_file, cited=False)

    assert fcs.purge_media_file(db_session, media_file)["deleted"] is True

    assert _assistant(client, user_token_headers, conversation_uuid)["source_state"] == (
        "source_deleted"
    )


def test_d_another_users_conversation_over_a_shared_recording_is_reached(
    normal_user, other_user, db_session, quiet_stores
):
    media_file = _file(db_session, normal_user)
    _, theirs = _answer(db_session, other_user, media_file, cited=True)
    unrelated_file = _file(db_session, normal_user)
    _, untouched = _answer(db_session, other_user, unrelated_file, cited=True)

    assert fcs.purge_media_file(db_session, media_file)["deleted"] is True

    assert _row(db_session, theirs).source_state == "source_deleted"
    assert _row(db_session, untouched).source_state is None


def test_e_a_takedown_hides_at_read_time_and_lifting_it_restores(
    client, user_token_headers, normal_user, db_session
):
    media_file = _file(db_session, normal_user)
    conversation_uuid, message_id = _answer(db_session, normal_user, media_file, cited=False)
    media_file.is_quarantined = True
    db_session.commit()

    hidden = _assistant(client, user_token_headers, conversation_uuid)
    assert (hidden["content"], hidden["source_state"]) == ("", "withdrawn")
    assert _row(db_session, message_id).content == ANSWER  # nothing was rewritten

    db_session.get(MediaFile, media_file.id).is_quarantined = False
    db_session.commit()

    restored = _assistant(client, user_token_headers, conversation_uuid)
    assert (restored["content"], restored["source_state"]) == (ANSWER, None)


def test_f_a_delete_that_bypassed_the_hook_is_recovered_by_the_sweep(normal_user, db_session):
    media_file = _file(db_session, normal_user)
    _, message_id = _answer(db_session, normal_user, media_file, cited=True)
    db_session.delete(media_file)  # no purge_media_file: the hook never ran
    db_session.commit()
    assert _row(db_session, message_id).source_state is None

    assert reconcile_orphaned_sources(db_session) >= 1
    db_session.commit()

    assert _row(db_session, message_id).source_state == "source_deleted"
    assert _row(db_session, message_id).content == ANSWER
    assert reconcile_orphaned_sources(db_session) == 0  # idempotent


def test_g_an_erasure_after_a_mark_still_withdraws(normal_user, db_session, quiet_stores):
    first = _file(db_session, normal_user)
    second = _file(db_session, normal_user)
    _, message_id = _answer(db_session, normal_user, first, cited=True)
    message_source_queries.insert_message_sources(
        db_session, message_id, [(str(second.uuid), False)]
    )
    db_session.commit()

    assert fcs.purge_media_file(db_session, first)["deleted"] is True
    assert _row(db_session, message_id).source_state == "source_deleted"
    summary: dict[str, Any] = {"legal_holds_skipped": 0, "errors": [], "media_files_deleted": 0}
    gdpr_erasure_steps._purge_files(db_session, [second], summary)

    row = _row(db_session, message_id)
    assert (row.content, row.source_state) == ("", "withdrawn")
