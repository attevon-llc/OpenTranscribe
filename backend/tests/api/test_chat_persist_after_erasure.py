"""A reply finished after an erasure landed mid-turn is withdrawn as it is written (issue #1213).

A turn reads its history and evidence, then streams for seconds. A GDPR erasure can commit in
that window: the destroy withdrew the answers that existed, but this reply did not exist yet, so
nothing reached it. ``_persist_reply`` therefore checks once, in the transaction that writes the
reply, whether a replayed answer is now withdrawn or a recording it was given is gone, and
withdraws the reply in that case. A recording that is simply gone is treated the same: the reason
cannot be told after the row is deleted, and the stronger action is the safe one (the window is
the length of one turn).
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest
from fixtures.chat_derived_rows import ANSWER
from fixtures.chat_derived_rows import answer_in
from fixtures.chat_derived_rows import conversation
from fixtures.chat_derived_rows import media_file
from fixtures.chat_derived_rows import silence_external_stores
from sqlalchemy import select

from app.core.enums import LLMProvider
from app.models.chat import ChatMessage
from app.services.chat.persistence import _persist_reply
from app.services.chat.turn import ChatTurn
from app.services.privacy import gdpr_erasure_steps

pytestmark = pytest.mark.xdist_group("chat_persist_after_erasure")

LLM = SimpleNamespace(config=SimpleNamespace(provider=LLMProvider.OPENAI, model="m"))


@pytest.fixture
def bridge(db_session, monkeypatch):
    silence_external_stores(monkeypatch)

    @contextmanager
    def scope():
        yield db_session
        db_session.commit()

    with patch("app.db.session_utils.session_scope", scope):
        yield db_session


def _erase(db_session, *files) -> None:
    summary = {"legal_holds_skipped": 0, "errors": [], "media_files_deleted": 0}
    gdpr_erasure_steps._purge_files(db_session, list(files), summary)
    assert summary["media_files_deleted"] == len(files), summary


def _persist(db_session, conv, *, history_ids=(), offered=()) -> ChatMessage:
    turn = ChatTurn(history_ids)
    turn.answer_parts.append(ANSWER)
    turn.finish_reason = "stop"
    turn.offered_citations = list(offered)
    message_uuid = str(uuid_pkg.uuid4())
    used = list(offered)
    _persist_reply(conv.id, message_uuid, turn, used, 0, LLM, False, "q")
    db_session.expire_all()
    return cast(
        ChatMessage,
        db_session.scalars(
            select(ChatMessage).where(ChatMessage.uuid == uuid_pkg.UUID(message_uuid))
        ).one(),
    )


def test_a_reply_that_replayed_an_answer_erased_meanwhile_is_withdrawn(bridge, normal_user):
    gone = media_file(bridge, normal_user)
    conv = conversation(bridge, normal_user)
    earlier = answer_in(bridge, conv, [(gone, True)])
    _erase(bridge, gone)  # lands after the turn read its history, before it persists

    reply = _persist(bridge, conv, history_ids=[earlier])

    assert (reply.content, reply.source_state) == ("", "withdrawn")


def test_a_reply_given_a_recording_erased_meanwhile_is_withdrawn(bridge, normal_user):
    gone = media_file(bridge, normal_user)
    conv = conversation(bridge, normal_user)
    offered = [{"id": 1, "file_uuid": str(gone.uuid), "snippet": "s"}]
    _erase(bridge, gone)

    reply = _persist(bridge, conv, offered=offered)

    assert (reply.content, reply.reasoning_content, reply.source_state) == ("", None, "withdrawn")


def test_a_reply_whose_sources_all_still_exist_is_written_as_it_is(bridge, normal_user):
    """The control: the same turn without an erasure keeps its text, so the checks above bite."""
    kept = media_file(bridge, normal_user)
    conv = conversation(bridge, normal_user)
    earlier = answer_in(bridge, conv, [(kept, True)])
    offered = [{"id": 1, "file_uuid": str(kept.uuid), "snippet": "s"}]

    reply = _persist(bridge, conv, history_ids=[earlier], offered=offered)

    assert (reply.content, reply.source_state) == (ANSWER, None)


def test_a_reply_that_replayed_an_ordinary_deletion_is_not_withdrawn(bridge, normal_user):
    """A replayed answer that was only marked ``source_deleted`` keeps the new reply as it is."""
    kept = media_file(bridge, normal_user)
    conv = conversation(bridge, normal_user)
    earlier = answer_in(bridge, conv, [(kept, True)])
    bridge.get(ChatMessage, earlier).source_state = "source_deleted"
    bridge.commit()

    reply = _persist(bridge, conv, history_ids=[earlier])

    assert (reply.content, reply.source_state) == (ANSWER, None)


def test_one_recording_offered_under_two_letter_cases_is_not_a_missing_one(bridge, normal_user):
    """The uuid is deduplicated after the cast, so ``ABC...`` and ``abc...`` are one recording."""
    kept = media_file(bridge, normal_user)
    conv = conversation(bridge, normal_user)
    offered = [
        {"id": 1, "file_uuid": str(kept.uuid).upper(), "snippet": "s"},
        {"id": 2, "file_uuid": str(kept.uuid).lower(), "snippet": "s"},
    ]

    reply = _persist(bridge, conv, offered=offered)

    assert (reply.content, reply.source_state) == (ANSWER, None)
