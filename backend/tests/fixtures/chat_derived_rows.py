"""Recordings, conversations and answers the deleted-source policy suites seed (issue #1213).

Shared by ``tests/api/test_chat_deleted_source_policy.py`` (what a destroy does to an answer's
text) and ``tests/api/test_chat_deleted_source_scope.py`` (what it does to the scopes, the
history and the metadata). The helpers commit, so the rows are visible inside the test savepoint.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import Any
from typing import cast

from fastapi import status
from sqlalchemy import text

from app.models.chat import ROLE_ASSISTANT
from app.models.chat import ROLE_USER
from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.models.chat import ChatProject
from app.models.media import MediaFile
from app.services.chat import message_source_queries
from app.services.files import file_cleanup_service as fcs

ANSWER = "The board approved the budget [1]."
REASONING = "The excerpt says the budget passed."
QUESTION = "What did the board decide?"


def silence_external_stores(monkeypatch) -> None:
    """Stub the object-storage, OpenSearch and speaker-aggregate seams of ``purge_media_file``."""
    monkeypatch.setattr(fcs, "_purge_external_copies", lambda plan: [])
    monkeypatch.setattr(fcs, "_refresh_surviving_centroids", lambda db, owner_id, plan: [])


def media_file(db_session, owner, **extra: Any) -> MediaFile:
    """A completed recording owned by ``owner``."""
    file_uuid = uuid_pkg.uuid4()
    row = MediaFile(
        uuid=file_uuid,
        user_id=owner.id,
        filename=f"derived-{file_uuid.hex[:8]}.wav",
        storage_path=f"derived-source-test/{file_uuid.hex}.wav",
        file_size=1,
        content_type="audio/wav",
        status="completed",
        **extra,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def conversation(
    db_session, owner, *, scope: dict | None = None, project: ChatProject | None = None
) -> ChatConversation:
    """A conversation with a pinned ``scope`` (``{}`` = all accessible), optionally in a project."""
    row = ChatConversation(
        uuid=uuid_pkg.uuid4(),
        user_id=owner.id,
        context=scope if scope is not None else {},
        project_id=project.id if project is not None else None,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def project(db_session, owner, *, scope: dict | None = None) -> ChatProject:
    """A chat project with a pinned default ``scope``."""
    row = ChatProject(uuid=uuid_pkg.uuid4(), user_id=owner.id, name="p", scope=scope)
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def answer_in(
    db_session,
    conv: ChatConversation,
    files: list[tuple[MediaFile, bool]],
    *,
    metadata: dict | None = None,
) -> int:
    """An assistant answer in ``conv`` that drew on ``files`` (``(file, cited)``); its id."""
    db_session.add(ChatMessage(conversation_id=conv.id, role=ROLE_USER, content=QUESTION))
    message = ChatMessage(
        conversation_id=conv.id,
        role=ROLE_ASSISTANT,
        content=ANSWER,
        reasoning_content=REASONING,
        citations=[
            {"id": 1, "file_uuid": str(f.uuid), "title": "t", "snippet": "s"}
            for f, cited in files
            if cited
        ]
        or None,
        msg_metadata=metadata,
    )
    db_session.add(message)
    db_session.flush()
    message_source_queries.insert_message_sources(
        db_session, int(message.id), [(str(f.uuid), cited) for f, cited in files]
    )
    db_session.commit()
    return int(message.id)


def answer(db_session, owner, file: MediaFile, *, cited: bool, scope: dict | None = None):
    """A new conversation whose answer drew on ``file``; ``(conversation uuid, message id)``."""
    conv = conversation(db_session, owner, scope=scope)
    return str(conv.uuid), answer_in(db_session, conv, [(file, cited)])


def assistant_over_http(client, headers, conversation_uuid: str) -> dict:
    """The conversation's assistant message as the list route serves it."""
    response = client.get(f"/api/chat/conversations/{conversation_uuid}/messages", headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    return next(m for m in response.json()["messages"] if m["role"] == ROLE_ASSISTANT)


def message_row(db_session, message_id: int) -> ChatMessage:
    """The message re-read from the database."""
    db_session.expire_all()
    return cast(ChatMessage, db_session.get(ChatMessage, message_id))


def scope_of(db_session, table: str, row_id: int) -> tuple[dict | None, Any]:
    """``(scope JSON, scope_withdrawn_at)`` as stored, read by SQL so the model is not trusted."""
    sql = {
        "chat_conversation": "SELECT context, scope_withdrawn_at FROM chat_conversation WHERE id = :i",
        "chat_project": "SELECT scope, scope_withdrawn_at FROM chat_project WHERE id = :i",
    }[table]
    row = db_session.execute(text(sql), {"i": row_id}).one()
    return row[0], row[1]
