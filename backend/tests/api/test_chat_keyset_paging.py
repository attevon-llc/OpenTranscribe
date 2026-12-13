"""The chat sidebar and a thread replay page by keyset cursor (``GET /chat/conversations``,
``GET /chat/conversations/{uuid}/messages``).

Needs the migrated Postgres (pending the wave run). Red against the OFFSET routes: they ignored
``cursor``, so the walk served page 1 forever (bounded by ``MAX_PAGES``) or, page by page,
repeated the conversation that a new message moved to the top. The plan half EXPLAINs the
captured page statements with ``enable_seqscan = off`` (``tests/app_plan.py``).
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from sqlalchemy import text

from app.db.list_indexes import CHAT_CONVERSATION_RECENCY
from app.models.chat import ROLE_USER
from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.services.chat.conversation_queries import list_conversation_page
from app.services.chat.conversation_queries import message_page

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _conversation(db, user, minutes: int | None, title: str = "kschat") -> ChatConversation:
    row = ChatConversation(
        uuid=uuid_pkg.uuid4(),
        user_id=user.id,
        title=title,
        context={},
        last_message_at=None if minutes is None else T0 + timedelta(minutes=minutes),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_a_thread_messaged_between_two_sidebar_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    # Ties on last_message_at, and a never-messaged thread (sorted by created_at).
    originals = [_conversation(db_session, normal_user, m) for m in (5, 4, 4, 3, None)]
    fetch = api_fetch(
        client,
        "/api/chat/conversations",
        params={"limit": 2},
        headers=user_token_headers,
        items="conversations",
    )

    def message_the_oldest() -> None:
        oldest = originals[3]
        oldest.last_message_at = datetime.now(UTC)
        db_session.commit()

    seen = walk_pages(fetch, between=message_the_oldest)

    # The re-activated thread jumped above the cursor: it is not served again, every other
    # thread exactly once.
    expected = {str(c.uuid) for c in originals} - {str(originals[3].uuid)}
    assert_each_once([k for k in seen if k != str(originals[3].uuid)], expected)
    assert len(seen) == len(set(seen))


def test_a_turn_appended_while_the_thread_is_paged_is_read_once_at_the_end(
    client, user_token_headers, normal_user, db_session
):
    conversation = _conversation(db_session, normal_user, 1)
    messages = []
    for i in range(5):
        message = ChatMessage(
            uuid=uuid_pkg.uuid4(), conversation_id=conversation.id, role=ROLE_USER, content=f"q{i}"
        )
        db_session.add(message)
        db_session.commit()
        messages.append(message)
    fetch = api_fetch(
        client,
        f"/api/chat/conversations/{conversation.uuid}/messages",
        params={"limit": 2},
        headers=user_token_headers,
        items="messages",
    )

    def append() -> None:
        late = ChatMessage(
            uuid=uuid_pkg.uuid4(), conversation_id=conversation.id, role=ROLE_USER, content="late"
        )
        db_session.add(late)
        db_session.commit()
        messages.append(late)

    seen = walk_pages(fetch, between=append)

    assert seen == [str(m.uuid) for m in messages]
    assert_each_once(seen, {str(m.uuid) for m in messages})


def test_a_foreign_cursor_is_422(client, user_token_headers):
    response = client.get(
        "/api/chat/conversations", params={"cursor": "nope"}, headers=user_token_headers
    )
    assert response.status_code == 422, response.text


def test_the_sidebar_page_seeks_on_the_recency_index(ddl_session, ddl_normal_user):
    ddl_session.execute(
        text(
            "INSERT INTO chat_conversation (uuid, user_id, title, context, is_archived, "
            "last_message_at) SELECT gen_random_uuid(), :user, 't' || g, '{}'::jsonb, false, "
            "now() - g * interval '1 minute' FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id},
    )
    ddl_session.execute(
        text(
            CHAT_CONVERSATION_RECENCY.create_sql().replace(
                "INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"
            )
        )
    )
    ddl_session.execute(text("ANALYZE chat_conversation"))

    def page(cursor: str | None) -> tuple[list[ChatConversation], str | None]:
        return list_conversation_page(
            ddl_session,
            user_id=ddl_normal_user.id,
            organization_id=None,
            archived=False,
            title_filter=None,
            limit=30,
            cursor=cursor,
        )

    first, cursor = page(None)
    assert len(first) == 30 and cursor is not None

    plan = explain_last(ddl_session, lambda: page(cursor), forced=True)

    assert_index_used(plan, CHAT_CONVERSATION_RECENCY.name)
    assert_no_seq_scan(plan, "chat_conversation")


def test_the_message_page_seeks_on_the_conversation_index(ddl_session, ddl_normal_user):
    # 300 messages in each of 400 conversations, interleaved by id as real traffic is. With one
    # conversation alone (the first version of this test) ``conversation_id = :c`` matches every
    # row, so reading the primary key in id order and filtering is as cheap as the index, and the
    # planner rightly takes it: the test then measured the seed, not the query.
    conversation = _conversation(ddl_session, ddl_normal_user, 1)
    others = ddl_session.execute(
        text(
            "INSERT INTO chat_conversation (uuid, user_id, title, context, is_archived) "
            "SELECT gen_random_uuid(), :user, 'other ' || g, '{}'::jsonb, false "
            "FROM generate_series(1, 399) g RETURNING id"
        ),
        {"user": ddl_normal_user.id},
    ).scalars()
    ids = [conversation.id, *others]
    ddl_session.execute(
        text(
            "INSERT INTO chat_message (uuid, conversation_id, role, content) "
            "SELECT gen_random_uuid(), (:ids)[1 + g % 400], 'user', 'm' || g "
            "FROM generate_series(1, 400 * 300) g"
        ),
        {"ids": ids},
    )
    ddl_session.execute(text("ANALYZE chat_message"))
    first, cursor = message_page(ddl_session, conversation.id, cursor=None, limit=100)
    assert len(first) == 100 and cursor is not None

    plan = explain_last(
        ddl_session,
        lambda: message_page(ddl_session, conversation.id, cursor=cursor, limit=100),
        forced=True,
    )

    assert_index_used(plan, "ix_chat_message_conversation")
    assert_no_seq_scan(plan, "chat_message")
